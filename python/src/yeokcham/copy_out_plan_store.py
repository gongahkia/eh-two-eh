"""Write and inspect durable copy-out Plans under their original request keys."""

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import _attachment_linux as native
from . import _observation_linux as linux
from . import codec
from . import copy_out_plan_schema as schema
from . import observation as obs
from .attachment_control import (
    AttachmentBinding,
    AttachmentClaimId,
    AttachmentSealId,
    NativeKey,
    _component,
    _decode,
)
from .attachment_reader import RecordedPhase, _AttachmentMetadata
from .attachment_writer import _native_errors
from .copy_out_plan import CopyOutPlan, CopyOutPlanId
from .errors import Code, ContentError
from .identities import CaptureId, RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_partial_recovery_store import (
    RestorePartialRecoveryReader,
    RestorePartialRecoveryStore,
    _PartialRecoveryReaderMetadata,
    _PartialRecoveryWriterMetadata,
)
from .restore_stage import load_copy_out_state


@dataclass(frozen=True)
class RecordedCopyOutPlan:
    key: bytes
    plan: CopyOutPlan

    @property
    def identity(self) -> CopyOutPlanId:
        return self.plan.identity


class _CopyOutReaderMetadata(_PartialRecoveryReaderMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)


class _CopyOutWriterMetadata(_PartialRecoveryWriterMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)


def _source_attachment(
    metadata: _AttachmentMetadata, db: sqlite3.Connection, space: WorkspaceId
) -> tuple[AttachmentClaimId, AttachmentSealId] | None:
    evidence = metadata._claim_evidence(db, space)
    if evidence is None or evidence.phase is not RecordedPhase.ACTIVATION:
        return None
    assert evidence.seal is not None
    return evidence.claim.identity, evidence.seal.identity


def _projection(plan: CopyOutPlan) -> tuple[bytes | int | None, ...]:
    claim, seal = plan.source_attachment or (None, None)
    return (
        plan.identity.raw,
        plan.target.sequence,
        plan.target_state.raw,
        codec.encode(plan.parent.value()),
        plan.leaf,
        codec.encode(plan.store_root.value()),
        None if claim is None else claim.raw,
        None if seal is None else seal.raw,
        plan.encode(),
    )


def _lookup(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    space: WorkspaceId,
    key: bytes,
) -> RecordedCopyOutPlan | None:
    row = db.execute(
        """SELECT id,target_seq,target_state,parent,leaf,store_root,source_claim,source_seal,wire
           FROM copy_out_plan WHERE space=? AND key=?""",
        (space.raw, key),
    ).fetchone()
    if row is None:
        return None
    try:
        plan = CopyOutPlan.decode(row[-1])
        if (
            plan.repository != metadata.repository
            or plan.target.workspace != space
            or _projection(plan) != row
            or metadata._capture(db, plan.target).snapshot != plan.target_state
            or (
                plan.source_attachment is not None
                and plan.source_attachment != _source_attachment(metadata, db, space)
            )
        ):
            raise StoreError("InvalidStore", "copy-out Plan projection changed")
    except ContentError as error:
        raise StoreError(
            "InvalidStore", f"invalid stored copy-out Plan: {error}"
        ) from error
    return RecordedCopyOutPlan(key, plan)


def _survey_destination(
    metadata: _AttachmentMetadata, parent: obs.RawPath, leaf: bytes
) -> tuple[AttachmentBinding, NativeKey]:
    with (
        _native_errors(),
        obs._binding(parent, metadata._protected_directories()) as chain,
    ):
        directory = chain[-1]
        if linux.casefold(directory) or len(leaf) > obs._name_max(directory, ()):
            raise StoreError(
                "RecoveryRequired", "unsupported copy-out destination namespace"
            )
        if native._present(directory, leaf):
            raise StoreError(
                "DestinationExists", "choose an unused copy-out destination"
            )
        if not os.access(b".", os.W_OK | os.X_OK, dir_fd=directory, effective_ids=True):
            raise StoreError(
                "RecoveryRequired", "copy-out destination parent is not writable"
            )
        boot = native.boot_id()
        binding = AttachmentBinding(
            parent, tuple(native._key(fd, boot) for fd in chain[1:])
        )
        return binding, native._key(metadata._files.root, boot)


def _avoid_recorded_roots(db: sqlite3.Connection, parent: AttachmentBinding) -> None:
    # Check recorded roots even if an attachment marker has been removed.
    ancestors = {(key.major, key.minor, key.handle) for key in parent.keys}
    for stage_wire, root_wire in db.execute(
        """SELECT c.stage_parent,s.root FROM attachment_claim c
           LEFT JOIN attachment_seal s ON s.claim=c.id"""
    ):
        stage = AttachmentBinding.parse(
            _decode(stage_wire, max_bytes=16384, max_items=1024, max_depth=8)
        ).keys[-1]
        roots = [stage]
        if root_wire is not None:
            roots.append(
                NativeKey.parse(
                    _decode(root_wire, max_bytes=256, max_items=9, max_depth=2), kind=2
                )
            )
        if any((key.major, key.minor, key.handle) in ancestors for key in roots):
            raise StoreError(
                "RecoveryRequired",
                "copy-out destination overlaps recorded attachment storage",
            )


class CopyOutPlanReader(RestorePartialRecoveryReader):
    """Inspect an immutable Plan by the source Space and original key."""

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _CopyOutReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_copy_out_plan(
        self, space: WorkspaceId, key: bytes
    ) -> RecordedCopyOutPlan | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            metadata._state(db, space)
            return _lookup(metadata, db, space, key)


class CopyOutPlanStore(RestorePartialRecoveryStore):
    """Record a Plan without creating a stage or touching the destination."""

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_CopyOutWriterMetadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_CopyOutWriterMetadata.open(path, repository, timeout=timeout))

    def plan_copy_out(
        self,
        target: CaptureId,
        *,
        target_state: SnapshotId,
        destination: Path | bytes,
        key: bytes,
    ) -> RecordedCopyOutPlan:
        """Plan exactly one retained Save at an absent leaf, or replay the original Plan."""
        _key(key)
        if type(target) is not CaptureId or type(target_state) is not SnapshotId:
            raise TypeError("copy-out needs an exact Save and State")
        if not isinstance(destination, (Path, bytes)):
            raise TypeError("copy-out destination must be a Path or raw bytes")
        raw = os.fsencode(destination)
        with _native_errors():
            parts = obs._components(raw)
        parent, leaf = parts[:-1], _component(parts[-1], first=True)
        if not parent:
            raise StoreError(
                "RecoveryRequired", "copy-out needs an existing parent below /home"
            )

        metadata = self._metadata
        space = target.workspace
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                retained = _lookup(metadata, db, space, key)
                if retained is None:
                    if metadata._capture(db, target).snapshot != target_state:
                        raise ContentError(
                            Code.INVALID_CONTENT,
                            "target Save does not name the exact State",
                        )
                    source = _source_attachment(metadata, db, space)
            if retained is not None:
                plan = retained.plan
                if (plan.target, plan.target_state, plan.destination) != (
                    target,
                    target_state,
                    raw,
                ):
                    raise StoreError(
                        "RequestMismatch", "original copy-out request inputs changed"
                    )
                self._seal_replay()
                return retained

            binding, root = _survey_destination(metadata, parent, leaf)
            plan = CopyOutPlan(
                metadata.repository, target, target_state, binding, leaf, root, source
            )
            load_copy_out_state(
                target_state,
                metadata._files.read,
                limits=metadata._capture_export_limits,
            )
            if _survey_destination(metadata, parent, leaf) != (binding, root):
                raise StoreError(
                    "RecoveryRequired", "copy-out destination parent binding changed"
                )
            projection = _projection(plan)
            with metadata._transaction("copy-out-plan") as db:
                _avoid_recorded_roots(db, binding)
                if db.execute(
                    "SELECT 1 FROM copy_out_plan WHERE id=?", (projection[0],)
                ).fetchone():
                    raise StoreError(
                        "RequestMismatch", "copy-out Plan already has an original key"
                    )
                db.execute(
                    "INSERT INTO copy_out_plan VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (projection[0], space.raw, key, *projection[1:]),
                )
            return RecordedCopyOutPlan(key, plan)
