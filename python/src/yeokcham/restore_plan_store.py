"""Durable restore intent and original-key replay for a fresh attached store."""

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import _attachment_linux as native
from . import restore_plan_schema, restore_selection_schema, restore_update_schema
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
from .identities import CaptureId, RecordId, RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError
from .observation import RawPath
from .private_store import MAX_SEQUENCE, CaptureResult, Resolver, _key, _workspace_id
from .restore_plan_intent import RestorePlanIntent, RestorePlanIntentId, UpdateChoices
from .restore_selection import decode_selection, selection_identity, selection_wire


@dataclass(frozen=True)
class RecordedRestorePlanIntent:
    key: bytes
    intent: RestorePlanIntent
    paths: tuple[RawPath, ...] = ()
    carry_choices: UpdateChoices | None = None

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


def _update_key(key: bytes) -> bytes:
    return hashlib.sha256(b"yeokcham/checkout-update-key/v1\0" + key).digest()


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
    carry_choices = None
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
        if intent.accepted is not None:
            accepted = db.execute(
                """SELECT u.record,u.snapshot FROM restore_update_intent u
                   JOIN workflow_basis b ON b.record=u.record AND b.snapshot=u.snapshot
                   WHERE u.intent=?""",
                (intent.identity.raw,),
            ).fetchone()
            record, state, digest = intent.accepted
            if accepted != (record.raw, state.raw) or digest != _update_key(key):
                raise StoreError(
                    "InvalidStore", "checkout update target binding changed"
                )
        if intent.carry is not None:
            from .checkout_update import choice_identity, decode_choices

            selection = db.execute(
                "SELECT choices FROM restore_update_carry WHERE intent=?", (row[0],)
            ).fetchone()
            if selection is None or choice_identity(selection[0]) != intent.carry[1]:
                raise StoreError("InvalidStore", "checkout update choices changed")
            carry_choices = decode_choices(selection[0])
    except ContentError as error:
        raise StoreError(
            "InvalidStore", f"invalid stored restore intent: {error}"
        ) from error
    return RecordedRestorePlanIntent(key, intent, paths, carry_choices)


def _current_intent(
    metadata: _WritableMetadata,
    db: sqlite3.Connection,
    expected: SpaceState,
    attachment: AttachmentReceipt,
    target: CaptureId,
    target_state: SnapshotId,
    selection: bytes | None,
    accepted: RecordId | None,
    choices: bytes | None,
    key: bytes,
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
    update = (
        None
        if accepted is None
        else _update_target(
            metadata,
            db,
            source.identity,
            source.snapshot,
            accepted,
            carry=choices is not None,
        )
    )
    if update is not None and (
        expected.next_sequence is None or expected.version >= MAX_SEQUENCE - 1
    ):
        raise StoreError("Exhausted", "checkout update needs a new private Save")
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
        accepted=None if update is None else (update[0], update[1], _update_key(key)),
        carry=None if update is None or choices is None else (update[2], choices),
    ), evidence


def _update_target(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    source: CaptureId,
    snapshot: SnapshotId,
    record: RecordId,
    *,
    carry: bool,
) -> tuple[RecordId, SnapshotId, SnapshotId]:
    from .reference_workflow_store import _checkout_basis

    if not metadata._governed_history:
        raise ContentError(Code.UNSUPPORTED, "update needs a verified team checkout")
    base = _checkout_basis(db, metadata, source.workspace, capture=source)
    if base is None:
        raise ContentError(
            Code.UNAVAILABLE,
            "This workspace has no team starting record. Open the accepted files with checkout.",
        )
    if base.state != snapshot and not carry:
        raise StoreError(
            "PrivateChanges",
            "Current Save contains private changes relative to its team base. "
            "Preview update RECORD --carry to keep them in this checkout.",
        )
    if base.record == record:
        raise StoreError(
            "AlreadyCurrent", "This checkout already uses that accepted record."
        )
    row = db.execute(
        "SELECT snapshot FROM workflow_basis WHERE record=?", (record.raw,)
    ).fetchone()
    if row is None:
        raise ContentError(
            Code.UNAVAILABLE,
            "Receive the signed invitation for that exact accepted record before updating.",
        )
    if not db.execute(
        """WITH RECURSIVE ancestry(record) AS (
               VALUES(?) UNION
               SELECT p.parent FROM workflow_parent p JOIN ancestry a USING(record)
           ) SELECT 1 FROM ancestry WHERE record=?""",
        (record.raw, base.record.raw),
    ).fetchone():
        raise ContentError(
            Code.INVALID_CONTENT,
            "That record is outside this checkout's forward history. "
            "Use reconcile for diverging heads or checkout to open a separate directory.",
        )
    return record, SnapshotId(row[0]), base.state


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
        accepted: RecordId | None = None,
        carry_choices: UpdateChoices | None = None,
    ) -> RecordedRestorePlanIntent:
        """Record the exact inputs for later planning and replay them by original key."""
        _key(key)
        raw_selection = selection_wire(paths) if paths else None
        selection = (
            None if raw_selection is None else selection_identity(key, raw_selection)
        )
        raw_choices = choices = None
        if carry_choices is not None:
            from .checkout_update import choice_identity, choice_wire

            if accepted is None or paths:
                raise ValueError("carried choices require an accepted checkout update")
            raw_choices = choice_wire(carry_choices)
            choices = choice_identity(raw_choices)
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
                        accepted,
                        choices,
                        key,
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
                    accepted,
                    choices,
                )
                with metadata._files.locked(
                    "metadata-access", exclusive=True, read_only=True
                ):
                    metadata._seal_database()
                return retained
            metadata._verify(intent.source_state)
            if intent.materialization_state != intent.source_state:
                metadata._verify(intent.materialization_state)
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
                    metadata,
                    db,
                    expected,
                    attachment,
                    target,
                    target_state,
                    selection,
                    accepted,
                    choices,
                    key,
                ) != (intent, evidence):
                    raise StoreError(
                        "Stale", "restore intent inputs changed before COMMIT"
                    )
                if raw_selection is not None:
                    restore_selection_schema.install(db)
                if intent.accepted is not None:
                    restore_update_schema.install(db, carry=intent.carry is not None)
                db.execute(
                    "INSERT INTO restore_plan_intent VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (projection[0], space.raw, key, *projection[1:]),
                )
                if raw_selection is not None:
                    db.execute(
                        "INSERT INTO restore_selection VALUES(?,?)",
                        (projection[0], raw_selection),
                    )
                if intent.accepted is not None:
                    record, state, _ = intent.accepted
                    db.execute(
                        "INSERT INTO restore_update_intent VALUES(?,?,?)",
                        (projection[0], record.raw, state.raw),
                    )
                if raw_choices is not None:
                    db.execute(
                        "INSERT INTO restore_update_carry VALUES(?,?)",
                        (projection[0], raw_choices),
                    )
                metadata._record_restore_binding(
                    db, space, intent.identity.raw, intent.rebind
                )
            with metadata._connection() as db:
                result = _lookup(metadata, db, space, key)
            if result != RecordedRestorePlanIntent(
                key,
                intent,
                tuple(sorted(paths)),
                None if carry_choices is None else tuple(sorted(carry_choices)),
            ):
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
        accepted: RecordId | None,
        choices: bytes | None,
    ) -> None:
        if (
            (intent.version, intent.source, intent.next_sequence)
            != (expected.version, expected.cursor, expected.next_sequence)
            or (intent.attachment_claim, intent.attachment_seal)
            != (attachment.claim.raw, attachment.seal.raw)
            or (intent.target, intent.target_state) != (target, target_state)
            or intent.selection != selection
            or (None if intent.accepted is None else intent.accepted[0]) != accepted
            or (None if intent.carry is None else intent.carry[1]) != choices
        ):
            raise StoreError(
                "RequestMismatch", "original restore request inputs changed"
            )
