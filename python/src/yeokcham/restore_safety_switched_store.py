"""Publish reserved Saves and select the exact Restore safety State occurrence."""

import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, Self

from . import restore_safety_switched_schema
from .attachment_reader import _AttachmentMetadata
from .detached_store import SpaceState
from .errors import ContentError
from .identities import CaptureId, RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError
from .private_store import MAX_SEQUENCE, Capture, _key, _workspace_id
from .restore_applying_store import _Application, _equal, _lookup, _required
from .restore_committed_store import CommitResult, RestoreReceipt
from .restore_materialized_store import _event, _reason
from .restore_numbered_retention import verify_numbered_stages
from .restore_operation_progress import OperationAction, OperationPhase
from .restore_operation_store import RestoreOperation, _append, _at_serial
from .restore_recovery_store import _prior_evidence
from .restore_safety_materialized_store import (
    RestoreSafetyMaterializedReader,
    RestoreSafetyMaterializedStore,
    _Coverage,
    _coverage,
    _load,
    _Record,
    _record,
    _SafetyMaterializedReaderMetadata,
    _SafetyMaterializedWriterMetadata,
    _verify_evidence,
)

_SWITCH = OperationAction.RECOVERY_SAFETY_COMMIT
_PAUSE = OperationAction.RECOVERY_SAFETY_COMMIT_PAUSE
_RESUME = OperationAction.RECOVERY_SAFETY_COMMIT_RESUME
_STARTS = (OperationAction.RECOVERY_SAFETY_MATERIALIZE, _RESUME)


class _SafetySwitchedReaderMetadata(_SafetyMaterializedReaderMetadata):
    profile = restore_safety_switched_schema.PROFILE
    _marker_prefix = restore_safety_switched_schema.MARKER
    _expected_schema = staticmethod(restore_safety_switched_schema.expected_schema)


class _SafetySwitchedWriterMetadata(_SafetyMaterializedWriterMetadata):
    profile = restore_safety_switched_schema.PROFILE
    _marker_prefix = restore_safety_switched_schema.MARKER
    _expected_schema = staticmethod(restore_safety_switched_schema.expected_schema)
    _install_schema = staticmethod(restore_safety_switched_schema.install)


@dataclass(frozen=True)
class _Selection:
    target: CaptureId
    safety: int | None
    recovery: int | None
    target_state: SnapshotId
    recovery_state: SnapshotId


def _selection(context: _Application, coverage: _Coverage) -> _Selection:
    original = context.operation.plan.intent
    plan = coverage.ready.plan
    safety = context.prepared.reserved_sequence
    recovery = coverage.ready.reserved_sequence
    target_state, recovery_state = plan.intent.result, plan.draft.observed_state
    if (
        target_state != context.inputs.checkpoint.working
        or (safety is None) != (target_state == original.source_state)
        or (recovery is None)
        != (recovery_state in (target_state, original.source_state))
        or (safety is not None and recovery is not None and recovery <= safety)
        or recovery == original.source.sequence
    ):
        raise StoreError(
            "InvalidStore", "Safety selection differs from its reserved Saves"
        )
    target = (
        original.source if safety is None else CaptureId(original.workspace, safety)
    )
    return _Selection(target, safety, recovery, target_state, recovery_state)


def _row(
    context: _Application, record: _Record, selection: _Selection, serial: int
) -> tuple[object, ...]:
    op = context.operation
    intent = op.plan.intent
    return (
        op.identity.raw,
        record.generation,
        serial,
        record.digest,
        intent.workspace.raw,
        op.plan.key,
        selection.target.sequence,
        selection.target_state.raw,
        selection.safety,
        selection.recovery,
        selection.recovery_state.raw,
        intent.version + 1,
    )


def _published_save(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    context: _Application,
    sequence: int,
    state: SnapshotId,
    role: Literal["safety", "recovery"],
) -> Capture:
    intent = context.operation.plan.intent
    capture = metadata._capture(db, CaptureId(intent.workspace, sequence))
    origin = db.execute(
        "SELECT safety_operation,safety_role FROM save WHERE space=? AND seq=?",
        (intent.workspace.raw, sequence),
    ).fetchone()
    if (
        origin != (context.operation.identity.raw, role)
        or capture.parent != intent.source
        or capture.snapshot != state
    ):
        raise StoreError(
            "InvalidStore", f"{role} Save differs from the Safety reservation"
        )
    return capture


def _read_switch(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    context: _Application,
    record: _Record,
    coverage: _Coverage,
) -> CommitResult | None:
    op = context.operation
    row = db.execute(
        """SELECT operation,generation,serial,proof,space,key,target_seq,target_state,
                  safety_seq,recovery_seq,recovery_state,version
           FROM restore_safety_committed WHERE operation=?""",
        (op.identity.raw,),
    ).fetchone()
    if row is None:
        if op.progress.action is _SWITCH:
            raise StoreError("InvalidStore", "Safety Switched lacks its receipt")
        return None
    selection = _selection(context, coverage)
    serial = row[2]
    if not record.serial < serial <= op.progress.serial or row != _row(
        context, record, selection, serial
    ):
        raise StoreError(
            "InvalidStore",
            "Safety Switched differs from its Materialized proof or reservations",
        )
    switched = _at_serial(db, op, serial)
    predecessor = _at_serial(db, op, serial - 1)
    if (
        switched.progress.action is not _SWITCH
        or predecessor.progress.action not in _STARTS
    ):
        raise StoreError(
            "InvalidStore", "Safety Switched lacks its exact publication event"
        )
    safety = (
        None
        if selection.safety is None
        else _published_save(
            metadata, db, context, selection.safety, selection.target_state, "safety"
        )
    )
    recovery = (
        None
        if selection.recovery is None
        else _published_save(
            metadata,
            db,
            context,
            selection.recovery,
            selection.recovery_state,
            "recovery",
        )
    )
    target = metadata._capture(db, selection.target) if safety is None else safety
    if target.snapshot != selection.target_state:
        raise StoreError("InvalidStore", "selected Save differs from the safety State")
    return CommitResult(
        switched, RestoreReceipt(target, safety, row[-1], recovery=recovery)
    )


class RestoreSafetySwitchedReader(RestoreSafetyMaterializedReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _SafetySwitchedReaderMetadata.open(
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
                coverage = _coverage(db, context, record.serial - 1, materialized=True)
                return _read_switch(metadata, db, context, record, coverage)
        return super().inspect_committed(space, key)


class RestoreSafetySwitchedStore(RestoreSafetyMaterializedStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _SafetySwitchedWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _SafetySwitchedWriterMetadata.open(path, repository, timeout=timeout)
        )

    def commit_restore(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> CommitResult:
        if self._safety_request(space, key, expected_serial, _STARTS):
            return self._switch_safety(space, key, expected_serial, resume=False)
        return super().commit_restore(space, key=key, expected_serial=expected_serial)

    def resume_commit(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        if self._safety_request(space, key, expected_serial, (_PAUSE,)):
            return self._switch_safety(
                space, key, expected_serial, resume=True
            ).operation
        return super().resume_commit(space, key=key, expected_serial=expected_serial)

    def _switch_safety(
        self,
        space: WorkspaceId,
        key: bytes,
        serial: int,
        *,
        resume: bool,
    ) -> CommitResult:
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                current = context.operation
                record = _record(db, context)
                if record is None:
                    raise StoreError(
                        "Stale", "Safety Switched needs a Materialized proof"
                    )
                if serial < current.progress.serial:
                    replay = _at_serial(db, current, serial + 1)
                    allowed = (_RESUME,) if resume else (_SWITCH, _PAUSE)
                    if replay.progress.action not in allowed:
                        raise StoreError(
                            "Stale", "original serial has a different transition"
                        )
                    if replay.progress.action is _SWITCH:
                        coverage = _coverage(
                            db, context, record.serial - 1, materialized=True
                        )
                        published = _read_switch(
                            metadata, db, context, record, coverage
                        )
                        if published is None or published.operation != replay:
                            raise StoreError(
                                "InvalidStore",
                                "Safety Switched replay lacks its receipt",
                            )
                    else:
                        published = CommitResult(replay, None)
                else:
                    if (
                        current.progress.serial != serial
                        or current.progress.action
                        not in ((_PAUSE,) if resume else _STARTS)
                    ):
                        raise StoreError(
                            "Stale", "Safety Switched needs the exact active serial"
                        )
                    coverage = _coverage(
                        db, context, record.serial - 1, materialized=True
                    )
                    predecessors = _prior_evidence(db, context, record.generation)
                    published = None
            if published is not None:
                self._seal_replay()
                return published

            if current.plan.intent.version == MAX_SEQUENCE:
                raise StoreError("Exhausted", "Space version exhausted")
            selection = _selection(context, coverage)
            outcome = _event(
                context,
                _RESUME if resume else _SWITCH,
                OperationPhase.MATERIALIZED if resume else OperationPhase.COMMITTED,
            )
            try:
                context.check_recovery_space()
                materialized = _load(metadata, context, record, coverage)
                assert materialized.proof is not None
                _verify_evidence(metadata, context, coverage, predecessors)
                metadata._verify(materialized.proof.retained_state)
                verify_numbered_stages(
                    metadata, context, coverage.ready.plan.draft.retained_stages
                )
            except (StoreError, ContentError, OSError) as error:
                if resume:
                    raise
                outcome = _event(context, _PAUSE, OperationPhase.PAUSED, _reason(error))

            with metadata._transaction("restore-safety-switch") as db:
                _equal(metadata, db, space, key, context)
                if _record(db, context) != record:
                    raise StoreError(
                        "Stale", "Safety Materialized proof changed before publication"
                    )
                if outcome.progress.action is not _SWITCH:
                    _append(db, outcome)
                    return CommitResult(outcome, None)
                db.execute(
                    "INSERT INTO restore_safety_committed VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    _row(context, record, selection, outcome.progress.serial),
                )
                _append(db, outcome)
                result = _read_switch(
                    metadata, db, replace(context, operation=outcome), record, coverage
                )
                if (
                    result is None
                    or result.receipt is None
                    or metadata._state(db, space)
                    != SpaceState(
                        space,
                        result.receipt.version,
                        result.receipt.target.identity,
                        context.state.next_sequence,
                    )
                ):
                    raise StoreError(
                        "InvalidStore", "Safety receipt differs from the Space switch"
                    )
            return result
