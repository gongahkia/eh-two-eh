"""Publish and select the Save for a Materialized Keep current Recovery."""

import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, Self

from . import restore_keep_switched_schema
from .attachment_reader import _AttachmentMetadata
from .detached_store import SpaceState
from .errors import ContentError
from .identities import CaptureId, RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError
from .private_store import MAX_SEQUENCE, Capture, _key, _workspace_id
from .restore_applying_store import _Application, _equal, _lookup, _ProofRow, _required
from .restore_committed_store import CommitResult, RestoreReceipt
from .restore_keep_current_store import (
    _SWITCHED,
    RestoreKeepCurrentReader,
    RestoreKeepCurrentStore,
    _KeepReaderMetadata,
    _KeepRow,
    _KeepWriterMetadata,
    _load,
    _record,
)
from .restore_materialized_store import _event, _reason
from .restore_numbered_retention import verify_numbered_stages
from .restore_operation_progress import OperationAction, OperationPhase
from .restore_operation_store import (
    RestoreOperation,
    _append,
    _at_serial,
    _lookup_operation,
)
from .restore_prepared_store import _expected_serial
from .restore_recovery_store import (
    RecoveryGeneration,
    _prior_evidence,
    _verify_recovery_pins,
)

_SWITCH = OperationAction.RECOVERY_COMMIT
_PAUSE = OperationAction.RECOVERY_COMMIT_PAUSE
_RESUME = OperationAction.RECOVERY_COMMIT_RESUME


class _KeepSwitchedReaderMetadata(_KeepReaderMetadata):
    profile = restore_keep_switched_schema.PROFILE
    _marker_prefix = restore_keep_switched_schema.MARKER
    _expected_schema = staticmethod(restore_keep_switched_schema.expected_schema)


class _KeepSwitchedWriterMetadata(_KeepWriterMetadata):
    profile = restore_keep_switched_schema.PROFILE
    _marker_prefix = restore_keep_switched_schema.MARKER
    _expected_schema = staticmethod(restore_keep_switched_schema.expected_schema)
    _install_schema = staticmethod(restore_keep_switched_schema.install)


@dataclass(frozen=True)
class _Selection:
    target: int
    recovery: int | None
    next_sequence: int | None


def _after(sequence: int) -> int | None:
    return None if sequence == MAX_SEQUENCE - 1 else sequence + 1


def _select(context: _Application, proof: _KeepRow) -> _Selection:
    intent = context.operation.plan.intent
    available = context.expected_next
    if proof.state == intent.source_state.raw:
        return _Selection(intent.source.sequence, None, available)
    if available is None:
        raise StoreError("Exhausted", "recovery Save sequence exhausted")
    return _Selection(available, available, _after(available))


def _published_save(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    context: _Application,
    sequence: int,
    snapshot: SnapshotId,
    role: Literal["safety", "recovery"],
) -> Capture:
    intent = context.operation.plan.intent
    capture = metadata._capture(db, CaptureId(intent.workspace, sequence))
    origin = db.execute(
        "SELECT keep_operation,keep_role FROM save WHERE space=? AND seq=?",
        (intent.workspace.raw, sequence),
    ).fetchone()
    if (
        origin != (context.operation.identity.raw, role)
        or capture.parent != intent.source
        or capture.snapshot != snapshot
    ):
        raise StoreError(
            "InvalidStore", f"{role} Save differs from its Keep current reservation"
        )
    return capture


def _read_switch(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    context: _Application,
    proof: _KeepRow,
) -> CommitResult | None:
    op = context.operation
    row = db.execute(
        """SELECT generation,serial,proof,space,key,target_seq,target_state,
                  safety_seq,recovery_seq,version FROM restore_keep_committed WHERE operation=?""",
        (op.identity.raw,),
    ).fetchone()
    if row is None:
        if op.progress.action in _SWITCHED:
            raise StoreError("InvalidStore", "Keep current Switched lacks its receipt")
        return None
    intent = op.plan.intent
    try:
        selection = _select(context, proof)
    except StoreError as error:
        raise StoreError(
            "InvalidStore", "Keep current switch lacks its recovery reservation"
        ) from error
    safety_seq = context.prepared.reserved_sequence
    if (
        op.progress.action not in _SWITCHED
        or not 0 < row[1] <= op.progress.serial
        or row
        != (
            proof.generation,
            row[1],
            proof.digest,
            intent.workspace.raw,
            op.plan.key,
            selection.target,
            proof.state,
            safety_seq,
            selection.recovery,
            intent.version + 1,
        )
    ):
        raise StoreError(
            "InvalidStore",
            "Keep current switch differs from its exact Materialized proof",
        )
    switched = _at_serial(db, op, row[1])
    if switched.progress.action is not _SWITCH or _at_serial(
        db, op, row[1] - 1
    ).progress.action not in (
        OperationAction.RECOVERY_MATERIALIZE,
        _RESUME,
    ):
        raise StoreError(
            "InvalidStore", "Keep current switch lacks its exact publication event"
        )
    if selection.recovery is None:
        target = metadata._capture(db, intent.source)
        if target.snapshot.raw != proof.state:
            raise StoreError(
                "InvalidStore", "selected source Save differs from the verified State"
            )
    else:
        target = _published_save(
            metadata,
            db,
            context,
            selection.recovery,
            SnapshotId(proof.state),
            "recovery",
        )
    safety = (
        None
        if safety_seq is None
        else _published_save(
            metadata,
            db,
            context,
            safety_seq,
            context.inputs.checkpoint.working,
            "safety",
        )
    )
    return CommitResult(switched, RestoreReceipt(target, safety, row[-1]))


def _verify(
    metadata: _AttachmentMetadata,
    context: _Application,
    proof: _KeepRow,
    confirmed: RecoveryGeneration,
    pairs: tuple[_ProofRow, ...],
    earlier: tuple[bytes, ...],
) -> None:
    context.check_recovery_space()
    _load(metadata, context, proof, confirmed)
    _verify_recovery_pins(
        metadata, context, confirmed.draft, proof.generation, pairs, earlier
    )
    verify_numbered_stages(metadata, context, confirmed.draft.retained_stages)


class RestoreKeepSwitchedReader(RestoreKeepCurrentReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _KeepSwitchedReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_committed(self, space: WorkspaceId, key: bytes) -> CommitResult | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            context = _lookup(metadata, db, space, key)
            if context is None:
                return None
            record = _record(db, context)
            if record is not None:
                return _read_switch(metadata, db, context, record[0])
        return super().inspect_committed(space, key)


class RestoreKeepSwitchedStore(RestoreKeepCurrentStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _KeepSwitchedWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_KeepSwitchedWriterMetadata.open(path, repository, timeout=timeout))

    def commit_restore(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> CommitResult:
        _expected_serial(expected_serial)
        if self._uses_keep_proof(space, key):
            return self._switch(space, key, expected_serial, resume=False)
        return super().commit_restore(space, key=key, expected_serial=expected_serial)

    def resume_commit(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        _expected_serial(expected_serial)
        if self._uses_keep_proof(space, key):
            return self._switch(space, key, expected_serial, resume=True).operation
        return super().resume_commit(space, key=key, expected_serial=expected_serial)

    def _uses_keep_proof(self, space: WorkspaceId, key: bytes) -> bool:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            op = _lookup_operation(metadata, db, space, key)
            return (
                op is not None
                and db.execute(
                    "SELECT 1 FROM restore_keep_current WHERE operation=?",
                    (op.identity.raw,),
                ).fetchone()
                is not None
            )

    def _switch(
        self, space: WorkspaceId, key: bytes, expected_serial: int, *, resume: bool
    ) -> CommitResult:
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                current = context.operation
                record = _record(db, context)
                if record is None:
                    raise StoreError(
                        "Stale", "Switched needs a Materialized Keep current proof"
                    )
                proof, confirmed = record
                published = _read_switch(metadata, db, context, proof)
                replay = (
                    _at_serial(db, current, expected_serial + 1)
                    if expected_serial < current.progress.serial
                    else None
                )
                if replay is None:
                    allowed = (
                        (_PAUSE,)
                        if resume
                        else (OperationAction.RECOVERY_MATERIALIZE, _RESUME)
                    )
                    if (
                        current.progress.serial != expected_serial
                        or current.progress.action not in allowed
                    ):
                        raise StoreError(
                            "Stale",
                            "Switched needs the exact Keep current or pause serial",
                        )
                    pairs, earlier = _prior_evidence(db, context, proof.generation)
            if replay is not None:
                allowed = (_RESUME,) if resume else (_SWITCH, _PAUSE)
                if replay.progress.action not in allowed:
                    raise StoreError(
                        "Stale", "original serial has a different transition"
                    )
                self._seal_replay()
                if replay.progress.action is _SWITCH:
                    assert published is not None
                    return published
                return CommitResult(replay, None)

            intent = current.plan.intent
            if intent.version == MAX_SEQUENCE:
                raise StoreError("Exhausted", "Space version exhausted")
            outcome = _event(
                context,
                _RESUME if resume else _SWITCH,
                OperationPhase.MATERIALIZED if resume else OperationPhase.COMMITTED,
            )
            try:
                _verify(metadata, context, proof, confirmed, pairs, earlier)
            except (StoreError, ContentError, OSError) as error:
                if resume:
                    raise
                outcome = _event(context, _PAUSE, OperationPhase.PAUSED, _reason(error))
            selection = (
                _select(context, proof) if outcome.progress.action is _SWITCH else None
            )
            with metadata._transaction("restore-keep-switch") as db:
                _equal(metadata, db, space, key, context)
                if _record(db, context) != record:
                    raise StoreError(
                        "Stale", "Keep current proof changed before Switched"
                    )
                if selection is not None:
                    db.execute(
                        "INSERT INTO restore_keep_committed VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            current.identity.raw,
                            proof.generation,
                            outcome.progress.serial,
                            proof.digest,
                            space.raw,
                            key,
                            selection.target,
                            proof.state,
                            context.prepared.reserved_sequence,
                            selection.recovery,
                            intent.version + 1,
                        ),
                    )
                _append(db, outcome)
                if selection is None:
                    return CommitResult(outcome, None)
                published = _read_switch(
                    metadata, db, replace(context, operation=outcome), proof
                )
                if (
                    published is None
                    or published.receipt is None
                    or metadata._state(db, space)
                    != SpaceState(
                        space,
                        intent.version + 1,
                        published.receipt.target.identity,
                        selection.next_sequence,
                    )
                ):
                    raise StoreError(
                        "InvalidStore",
                        "Keep current Save publication and selection differ",
                    )
                return published
