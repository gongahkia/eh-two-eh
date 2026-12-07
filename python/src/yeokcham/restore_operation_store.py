"""Track and inspect restore preparation by its original Plan request key."""

import os
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self

from . import _attachment_linux as native
from . import restore_operation_schema
from .attachment_reader import AttachmentEvidence, _AttachmentMetadata
from .detached_store import SpaceState
from .errors import Code, ContentError
from .identities import RepositoryId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_operation_progress import (
    MAX_SERIAL,
    OperationAction,
    OperationPhase,
    OperationProgress,
    PauseReason,
    RestoreOperationId,
)
from .restore_plan_store import (
    RecordedRestorePlanIntent,
    RestorePlanReader,
    RestorePlanStore,
    _lookup,
    _PlanReaderMetadata,
    _PlanWriterMetadata,
)


@dataclass(frozen=True)
class RestoreOperation:
    identity: RestoreOperationId
    plan: RecordedRestorePlanIntent
    progress: OperationProgress


@dataclass(frozen=True)
class RestoreRecoveryInspection:
    operation: RestoreOperation
    blocker: PauseReason | None


class _OperationReaderMetadata(_PlanReaderMetadata):
    profile = restore_operation_schema.PROFILE
    _marker_prefix = restore_operation_schema.MARKER
    _expected_schema = staticmethod(restore_operation_schema.expected_schema)


class _OperationWriterMetadata(_PlanWriterMetadata):
    profile = restore_operation_schema.PROFILE
    _marker_prefix = restore_operation_schema.MARKER
    _expected_schema = staticmethod(restore_operation_schema.expected_schema)
    _install_schema = staticmethod(restore_operation_schema.install)


def _event(
    serial: int, action: str, phase: str, reason: str | None
) -> OperationProgress:
    try:
        return OperationProgress.from_row(serial, action, phase, reason)
    except ContentError as error:
        raise StoreError(
            "InvalidStore", f"invalid restore progress: {error}"
        ) from error


def _latest(
    db: sqlite3.Connection, plan: RecordedRestorePlanIntent
) -> RestoreOperation | None:
    row = db.execute(
        """SELECT o.id,e.serial,e.action,e.phase,e.reason
           FROM restore_operation o
           LEFT JOIN restore_operation_event e ON e.operation=o.id
           WHERE o.intent=? ORDER BY e.serial DESC LIMIT 1""",
        (plan.identity.raw,),
    ).fetchone()
    if row is None:
        return None
    raw, serial, action, phase, reason = row
    try:
        identity = RestoreOperationId(raw)
    except (TypeError, ValueError) as error:
        raise StoreError(
            "InvalidStore", "invalid restore operation identity"
        ) from error
    return RestoreOperation(identity, plan, _event(serial, action, phase, reason))


def _lookup_operation(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    space: WorkspaceId,
    key: bytes,
) -> RestoreOperation | None:
    plan = _lookup(metadata, db, space, key)
    return None if plan is None else _latest(db, plan)


def _at_serial(
    db: sqlite3.Connection,
    operation: RestoreOperation,
    serial: int,
) -> RestoreOperation:
    row = db.execute(
        """SELECT serial,action,phase,reason FROM restore_operation_event
           WHERE operation=? AND serial=?""",
        (operation.identity.raw, serial),
    ).fetchone()
    if row is None:
        raise StoreError("InvalidStore", "restore operation progress is missing")
    return replace(operation, progress=_event(*row))


def _inputs(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    operation: RestoreOperation,
) -> tuple[SpaceState, AttachmentEvidence]:
    intent = operation.plan.intent
    space = intent.workspace
    evidence = metadata._restore_attachment(
        db, space, intent.identity.raw, intent.rebind
    )
    if evidence is None or evidence.seal is None:
        raise StoreError("InvalidStore", "restore operation attachment is missing")
    return metadata._state(db, space), evidence


def _same_preimage(operation: RestoreOperation, state: SpaceState) -> bool:
    intent = operation.plan.intent
    return (state.version, state.cursor, state.next_sequence) == (
        intent.version,
        intent.source,
        intent.next_sequence,
    )


def _blocker(
    metadata: _AttachmentMetadata,
    operation: RestoreOperation,
    state: SpaceState,
    evidence: AttachmentEvidence,
) -> PauseReason | None:
    if not _same_preimage(operation, state):
        return PauseReason.SPACE_CHANGED
    seal = evidence.seal
    assert seal is not None
    placement = native.inspect(evidence.claim, seal, metadata._protected_directories())
    if placement is not native.Placement.DESTINATION:
        return PauseReason.ATTACHMENT_UNAVAILABLE
    intent = operation.plan.intent
    try:
        metadata._verify(intent.source_state)
        if intent.materialization_state != intent.source_state:
            metadata._verify(intent.materialization_state)
    except ContentError as error:
        if error.code is Code.UNAVAILABLE:
            return PauseReason.STATE_UNAVAILABLE
        if error.code is Code.INTEGRITY:
            return PauseReason.STATE_INVALID
        if error.code is Code.RESOURCE_LIMIT:
            return PauseReason.STATE_UNVERIFIED
        raise
    except OSError:
        return PauseReason.STATE_UNVERIFIED
    except StoreError as error:
        if error.code in ("StorageIO", "StorageFull"):
            return PauseReason.STATE_UNVERIFIED
        raise
    return None


def _append(db: sqlite3.Connection, operation: RestoreOperation) -> None:
    db.execute(
        "INSERT INTO restore_operation_event VALUES(?,?,?,?,?)",
        (operation.identity.raw, *operation.progress.projection()),
    )


class RestoreOperationReader(RestorePlanReader):
    """Inspect durable progress and check current preparation blockers."""

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _OperationReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_operation(
        self, space: WorkspaceId, key: bytes
    ) -> RestoreOperation | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            return _lookup_operation(metadata, db, space, key)

    def inspect_recovery(
        self, space: WorkspaceId, key: bytes
    ) -> RestoreRecoveryInspection | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader():
            with metadata._connection() as db:
                operation = _lookup_operation(metadata, db, space, key)
                if operation is None:
                    return None
                state, evidence = _inputs(metadata, db, operation)
            return RestoreRecoveryInspection(
                operation, _blocker(metadata, operation, state, evidence)
            )

    def operation_history(
        self,
        space: WorkspaceId,
        key: bytes,
        *,
        after: int = -1,
        limit: int = 1000,
    ) -> tuple[OperationProgress, ...]:
        _workspace_id(space)
        _key(key)
        if (
            type(after) is not int
            or not -1 <= after <= MAX_SERIAL
            or type(limit) is not int
            or not 1 <= limit <= 1000
        ):
            raise ValueError("invalid restore operation history bounds")
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            operation = _lookup_operation(metadata, db, space, key)
            if operation is None:
                return ()
            return tuple(
                _event(*row)
                for row in db.execute(
                    """SELECT serial,action,phase,reason FROM restore_operation_event
                       WHERE operation=? AND serial>? ORDER BY serial LIMIT ?""",
                    (operation.identity.raw, after, limit),
                )
            )


class RestoreOperationStore(RestorePlanStore):
    """Record preparation progress in the same SQLite database as its Plan intent."""

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _OperationWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_OperationWriterMetadata.open(path, repository, timeout=timeout))

    def start_operation(self, space: WorkspaceId, *, key: bytes) -> RestoreOperation:
        """Record tracking for the existing intent and return its initial event."""
        _key(key)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._transaction("restore-operation") as db:
                plan = _lookup(metadata, db, space, key)
                if plan is None:
                    raise ContentError(
                        Code.UNAVAILABLE, "restore Plan intent not found"
                    )
                current = _latest(db, plan)
                if current is not None:
                    initial = _at_serial(db, current, 0)
                else:
                    initial = RestoreOperation(
                        RestoreOperationId(os.urandom(16)),
                        plan,
                        OperationProgress(
                            0, OperationAction.START, OperationPhase.PENDING_PREPARATION
                        ),
                    )
                    db.execute(
                        "INSERT INTO restore_operation VALUES(?,?,0)",
                        (initial.identity.raw, plan.identity.raw),
                    )
                    _append(db, initial)
            if current is not None:
                self._seal_replay()
            return initial

    def pause_operation(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        return self._transition(space, key, expected_serial, OperationAction.PAUSE)

    def retry_operation(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        return self._transition(space, key, expected_serial, OperationAction.RETRY)

    def _seal_replay(self) -> None:
        metadata = self._metadata
        with metadata._files.locked("metadata-access", exclusive=True, read_only=True):
            metadata._seal_database()

    def _transition(
        self,
        space: WorkspaceId,
        key: bytes,
        expected_serial: int,
        action: OperationAction,
    ) -> RestoreOperation:
        _key(key)
        if type(expected_serial) is not int or not 0 <= expected_serial <= MAX_SERIAL:
            raise ValueError("invalid restore operation serial")
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                current = _lookup_operation(metadata, db, space, key)
                if current is None:
                    raise ContentError(
                        Code.UNAVAILABLE, "restore operation not found for original key"
                    )
                if current.progress.serial < expected_serial:
                    raise StoreError(
                        "Stale", "restore operation serial has not been reached"
                    )
                retained = None
                if current.progress.serial > expected_serial:
                    retained = _at_serial(db, current, expected_serial + 1)
                    if retained.progress.action is not action:
                        raise StoreError(
                            "Stale",
                            "restore operation serial has a different transition",
                        )
                elif expected_serial == MAX_SERIAL:
                    raise StoreError(
                        "Exhausted", "restore operation event serial exhausted"
                    )
                elif current.progress.phase in (
                    OperationPhase.PREPARED,
                    OperationPhase.APPLYING,
                    OperationPhase.MATERIALIZED,
                    OperationPhase.COMMITTED,
                    OperationPhase.COMPLETED,
                    OperationPhase.CANCELLED,
                    OperationPhase.RECOVERY,
                ) or current.progress.action in (
                    OperationAction.APPLY_PAUSE,
                    OperationAction.MATERIALIZE_PAUSE,
                    OperationAction.COMMIT_PAUSE,
                    OperationAction.COMPLETE_PAUSE,
                    OperationAction.CANCEL_PAUSE,
                    OperationAction.RECOVERY_PAUSE,
                    OperationAction.RECOVERY_MATERIALIZE_PAUSE,
                    OperationAction.RECOVERY_COMMIT_PAUSE,
                    OperationAction.RECOVERY_COMPLETE_PAUSE,
                ):
                    raise StoreError("Stale", "restore requires its executor lifecycle")
                elif action is OperationAction.PAUSE:
                    if current.progress.phase is OperationPhase.PAUSED:
                        raise StoreError("Stale", "restore operation is already paused")
                else:
                    state, evidence = _inputs(metadata, db, current)
            if retained is not None:
                self._seal_replay()
                return retained
            if action is OperationAction.PAUSE:
                reason: PauseReason | None = PauseReason.REQUESTED
            else:
                reason = _blocker(metadata, current, state, evidence)
            with metadata._transaction("restore-operation") as db:
                if _lookup_operation(metadata, db, space, key) != current:
                    raise StoreError("Stale", "restore operation changed before COMMIT")
                if reason is None and not _same_preimage(
                    current, metadata._state(db, space)
                ):
                    reason = PauseReason.SPACE_CHANGED
                result = replace(
                    current,
                    progress=OperationProgress(
                        expected_serial + 1,
                        action,
                        OperationPhase.PENDING_PREPARATION
                        if reason is None
                        else OperationPhase.PAUSED,
                        reason,
                    ),
                )
                _append(db, result)
            return result
