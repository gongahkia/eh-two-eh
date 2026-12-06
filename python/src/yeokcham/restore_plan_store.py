"""Durable restore intent and original-key replay for a fresh attached store."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import _attachment_linux as native
from . import restore_plan_schema, restore_selection_schema
from .attachment_control import AttachmentClaimId, AttachmentSealId
from .attachment_reader import (
    AttachmentEvidence,
    AttachmentReader,
    RecordedPhase,
    _AttachmentMetadata,
)
from .attachment_writer import AttachmentReceipt, AttachmentWriter, _WritableMetadata
from .detached_store import SpaceState
from .errors import Code, ContentError
from .identities import CaptureId, RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError
from .observation import RawPath
from .private_store import CaptureResult, Resolver, _key, _workspace_id
from .restore_plan_intent import RestorePlanIntent, RestorePlanIntentId
from .restore_selection import decode_selection, selection_identity, selection_wire


@dataclass(frozen=True)
class RecordedRestorePlanIntent:
    key: bytes
    intent: RestorePlanIntent
    paths: tuple[RawPath, ...] = ()

    @property
    def identity(self) -> RestorePlanIntentId:
        return self.intent.identity


class _PlanReaderMetadata(_AttachmentMetadata):
    profile = restore_plan_schema.PROFILE
    _marker_prefix = restore_plan_schema.MARKER
    _expected_schema = staticmethod(restore_plan_schema.expected_schema)


class _PlanWriterMetadata(_WritableMetadata):
    profile = restore_plan_schema.PROFILE
    _marker_prefix = restore_plan_schema.MARKER
    _expected_schema = staticmethod(restore_plan_schema.expected_schema)
    _install_schema = staticmethod(restore_plan_schema.install)


def _projection(intent: RestorePlanIntent) -> tuple[bytes | int | None, ...]:
    return (
        intent.identity.raw,
        intent.attachment_claim,
        intent.attachment_seal,
        intent.attachment_token,
        intent.version,
        intent.source.sequence,
        intent.source_state.raw,
        intent.next_sequence,
        intent.target.sequence,
        intent.target_state.raw,
        intent.encode(),
    )


def _lookup(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    space: WorkspaceId,
    key: bytes,
) -> RecordedRestorePlanIntent | None:
    row = db.execute(
        """SELECT id,attachment_claim,attachment_seal,attachment_token,expected_version,
                  source_seq,source_state,expected_next,target_seq,target_state,wire
           FROM restore_plan_intent WHERE space=? AND key=?""",
        (space.raw, key),
    ).fetchone()
    if row is None:
        return None
    paths: tuple[RawPath, ...] = ()
    try:
        intent = RestorePlanIntent.decode(row[-1])
        if (
            intent.repository != metadata.repository
            or intent.workspace != space
            or _projection(intent) != row
        ):
            raise StoreError("InvalidStore", "restore intent projection changed")
        attachment = metadata._restore_attachment(
            db, space, intent.identity.raw, intent.rebind
        )
        if (
            attachment is None
            or attachment.phase is not RecordedPhase.ACTIVATION
            or attachment.seal is None
            or attachment.claim.identity.raw != intent.attachment_claim
            or attachment.claim.token.raw != intent.attachment_token
            or attachment.seal.identity.raw != intent.attachment_seal
            or metadata._capture(db, intent.source).snapshot != intent.source_state
            or metadata._capture(db, intent.target).snapshot != intent.target_state
        ):
            raise StoreError("InvalidStore", "restore intent ownership changed")
        if intent.selection is not None:
            selection = db.execute(
                "SELECT paths FROM restore_selection WHERE intent=?", (row[0],)
            ).fetchone()
            if (
                selection is None
                or selection_identity(key, selection[0]) != intent.selection
            ):
                raise StoreError("InvalidStore", "restore selection binding changed")
            paths = decode_selection(selection[0])
    except ContentError as error:
        raise StoreError(
            "InvalidStore", f"invalid stored restore intent: {error}"
        ) from error
    return RecordedRestorePlanIntent(key, intent, paths)


def _current_intent(
    metadata: _WritableMetadata,
    db: sqlite3.Connection,
    expected: SpaceState,
    attachment: AttachmentReceipt,
    target: CaptureId,
    target_state: SnapshotId,
    selection: bytes | None,
) -> tuple[RestorePlanIntent, AttachmentEvidence]:
    space = expected.workspace
    if metadata._state(db, space) != expected:
        raise StoreError("Stale", "restore intent Space preimage changed")
    if expected.cursor is None:
        raise ContentError(Code.UNAVAILABLE, "restore intent requires a current Save")
    evidence, rebind = metadata._restore_intent_attachment(db, space)
    if (
        evidence is None
        or evidence.phase is not RecordedPhase.ACTIVATION
        or evidence.seal is None
    ):
        raise StoreError(
            "RecoveryRequired", "Space has no recorded attachment activation"
        )
    if (evidence.claim.identity, evidence.seal.identity) != (
        attachment.claim,
        attachment.seal,
    ):
        raise StoreError(
            "IdentityMismatch", "restore intent attachment does not match this Space"
        )
    if metadata._capture(db, target).snapshot != target_state:
        raise ContentError(
            Code.INVALID_CONTENT, "target Save does not name the exact State"
        )
    source = metadata._capture(db, expected.cursor)
    return RestorePlanIntent(
        repository=metadata.repository,
        attachment_claim=attachment.claim.raw,
        attachment_seal=attachment.seal.raw,
        attachment_token=evidence.claim.token.raw,
        version=expected.version,
        source=source.identity,
        source_state=source.snapshot,
        next_sequence=expected.next_sequence,
        target=target,
        target_state=target_state,
        rebind=rebind,
        selection=selection,
    ), evidence


class RestorePlanReader(AttachmentReader):
    """Read historical restore intent without reading working files."""

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _PlanReaderMetadata.open(path, repository, timeout=timeout, read_only=True)
        )

    def inspect_plan(
        self, space: WorkspaceId, key: bytes
    ) -> RecordedRestorePlanIntent | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            metadata._state(db, space)
            return _lookup(metadata, db, space, key)


class RestorePlanStore(AttachmentWriter):
    """Write restore intent in the same SQLite database as its Save and attachment."""

    def __init__(self, metadata: _PlanWriterMetadata):
        self._metadata = metadata

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_PlanWriterMetadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_PlanWriterMetadata.open(path, repository, timeout=timeout))

    def workspace(self, space: WorkspaceId) -> SpaceState:
        return self._metadata.workspace(space)

    def append_capture(
        self,
        space: WorkspaceId,
        snapshot: SnapshotId,
        resolver: Resolver,
        *,
        expected: SpaceState,
        key: bytes,
    ) -> CaptureResult:
        """Record an already assembled State through the existing Save writer."""
        return self._metadata.append_capture(
            space,
            snapshot,
            resolver,
            expected=expected,
            key=key,
        )

    def record_plan(
        self,
        *,
        expected: SpaceState,
        attachment: AttachmentReceipt,
        target: CaptureId,
        target_state: SnapshotId,
        key: bytes,
        paths: tuple[RawPath, ...] = (),
    ) -> RecordedRestorePlanIntent:
        """Record the exact inputs for later planning and replay them by original key."""
        _key(key)
        raw_selection = selection_wire(paths) if paths else None
        selection = (
            None if raw_selection is None else selection_identity(key, raw_selection)
        )
        if (
            type(expected) is not SpaceState
            or type(attachment) is not AttachmentReceipt
            or type(attachment.claim) is not AttachmentClaimId
            or type(attachment.seal) is not AttachmentSealId
            or type(target) is not CaptureId
            or type(target_state) is not SnapshotId
        ):
            raise TypeError(
                "exact Space preimage, attachment receipt, Save and State required"
            )
        space = expected.workspace
        if target.workspace != space:
            raise ContentError(
                Code.INVALID_CONTENT, "target Save belongs to a different Space"
            )
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                retained = _lookup(metadata, db, space, key)
                if retained is None:
                    intent, evidence = _current_intent(
                        metadata,
                        db,
                        expected,
                        attachment,
                        target,
                        target_state,
                        selection,
                    )
                    if db.execute(
                        "SELECT 1 FROM restore_plan_intent WHERE id=?",
                        (intent.identity.raw,),
                    ).fetchone():
                        raise StoreError(
                            "RequestMismatch",
                            "restore intent already has an original key",
                        )
            if retained is not None:
                self._verify_replay(
                    retained.intent,
                    expected,
                    attachment,
                    target,
                    target_state,
                    selection,
                )
                with metadata._files.locked(
                    "metadata-access", exclusive=True, read_only=True
                ):
                    metadata._seal_database()
                return retained
            metadata._verify(intent.source_state)
            if intent.target_state != intent.source_state:
                metadata._verify(intent.target_state)
            seal = evidence.seal
            assert seal is not None
            placement = native.inspect(
                evidence.claim, seal, metadata._protected_directories()
            )
            if placement is not native.Placement.DESTINATION:
                raise StoreError(
                    "RecoveryRequired",
                    f"restore intent attachment placement: {placement.value}",
                )
            projection = _projection(intent)
            with metadata._transaction("restore-plan") as db:
                if _current_intent(
                    metadata, db, expected, attachment, target, target_state, selection
                ) != (intent, evidence):
                    raise StoreError(
                        "Stale", "restore intent inputs changed before COMMIT"
                    )
                if raw_selection is not None:
                    restore_selection_schema.install(db)
                db.execute(
                    "INSERT INTO restore_plan_intent VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (projection[0], space.raw, key, *projection[1:]),
                )
                if raw_selection is not None:
                    db.execute(
                        "INSERT INTO restore_selection VALUES(?,?)",
                        (projection[0], raw_selection),
                    )
                metadata._record_restore_binding(
                    db, space, intent.identity.raw, intent.rebind
                )
            with metadata._connection() as db:
                result = _lookup(metadata, db, space, key)
            if result != RecordedRestorePlanIntent(key, intent, tuple(sorted(paths))):
                raise StoreError(
                    "RecoveryRequired", "durable restore intent could not be confirmed"
                )
            return result

    @staticmethod
    def _verify_replay(
        intent: RestorePlanIntent,
        expected: SpaceState,
        attachment: AttachmentReceipt,
        target: CaptureId,
        target_state: SnapshotId,
        selection: bytes | None,
    ) -> None:
        if (
            (intent.version, intent.source, intent.next_sequence)
            != (expected.version, expected.cursor, expected.next_sequence)
            or (intent.attachment_claim, intent.attachment_seal)
            != (attachment.claim.raw, attachment.seal.raw)
            or (intent.target, intent.target_state) != (target, target_state)
            or intent.selection != selection
        ):
            raise StoreError(
                "RequestMismatch", "original restore request inputs changed"
            )
