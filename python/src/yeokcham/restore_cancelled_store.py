"""Cancel an unmoved Prepared restore under the original request key."""

import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, Self

from . import codec, restore_cancelled_schema
from .attachment_control import NativeKey
from .attachment_reader import _AttachmentMetadata
from .attachment_writer import _native_errors
from .errors import Code, ContentError
from .identities import RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_applying_store import _Application, _equal, _lookup, _required
from .restore_completed_store import (
    RestoreCompletedReader,
    RestoreCompletedStore,
    _CompletedReaderMetadata,
    _CompletedWriterMetadata,
)
from .restore_materialized_native import _members
from .restore_materialized_store import _event, _reason
from .restore_operation_progress import OperationAction, OperationPhase, PauseReason
from .restore_operation_store import RestoreOperation, _append, _at_serial
from .restore_prepared_store import (
    _check_reserved,
    _expected_serial,
    _private_stage,
    _verify,
)
from .restore_staged_plan import StagedPlanId, StageInputs

_AFTER_CONFIRMATION = {
    OperationPhase.APPLYING: OperationAction.APPLY_PAUSE,
    OperationPhase.MATERIALIZED: OperationAction.COMMIT_PAUSE,
    OperationPhase.COMMITTED: OperationAction.COMPLETE_PAUSE,
}


@dataclass(frozen=True)
class CancellationReceipt:
    plan: StagedPlanId
    generation: NativeKey
    retired_sequence: int | None

    @property
    def label(self) -> Literal["Cancelled"]:
        return "Cancelled"


@dataclass(frozen=True)
class CancellationResult:
    operation: RestoreOperation
    receipt: CancellationReceipt | None


class _CancelledReaderMetadata(_CompletedReaderMetadata):
    profile = restore_cancelled_schema.PROFILE
    _marker_prefix = restore_cancelled_schema.MARKER
    _expected_schema = staticmethod(restore_cancelled_schema.expected_schema)


class _CancelledWriterMetadata(_CompletedWriterMetadata):
    profile = restore_cancelled_schema.PROFILE
    _marker_prefix = restore_cancelled_schema.MARKER
    _expected_schema = staticmethod(restore_cancelled_schema.expected_schema)
    _install_schema = staticmethod(restore_cancelled_schema.install)


def _projection(context: _Application, serial: int) -> tuple[int, int, bytes, bytes]:
    staged = context.prepared.staged
    return (
        serial,
        context.prepared.operation.progress.serial,
        staged.identity.raw,
        codec.encode(staged.stage.value()),
    )


def _read_cancelled(
    db: sqlite3.Connection, context: _Application
) -> CancellationResult | None:
    operation = context.operation
    row = db.execute(
        """SELECT serial,prepared_serial,plan,generation
           FROM restore_cancelled WHERE operation=?""",
        (operation.identity.raw,),
    ).fetchone()
    cancelled = operation.progress.phase is OperationPhase.CANCELLED
    if row is None:
        if cancelled:
            raise StoreError("InvalidStore", "Cancelled operation lacks its receipt")
        return None
    if not cancelled or row != _projection(context, operation.progress.serial):
        raise StoreError("InvalidStore", "cancellation receipt differs from Prepared")
    prepared = context.prepared
    return CancellationResult(
        operation,
        CancellationReceipt(
            prepared.staged.identity, prepared.staged.stage, prepared.reserved_sequence
        ),
    )


def _verify_unmoved(
    metadata: _AttachmentMetadata,
    context: _Application,
    other_roots: tuple[SnapshotId, ...],
    projection: tuple[StageInputs, NativeKey] | None = None,
) -> None:
    _check_reserved(context.state, context.inputs, context.prepared)
    for root in other_roots:
        metadata._verify(root)
    staged = context.prepared.staged
    _verify(metadata, context.inputs, staged, cancellation_projection=projection)
    # ordinary observation excludes a root .git entry, even in a private stage
    with _native_errors():
        inputs, generation = (
            (context.inputs, staged.stage) if projection is None else projection
        )
        private = _private_stage(metadata, inputs)
        if private.locate(staged.nonce) != b"0":
            raise StoreError("RecoveryRequired", "ambiguous cancellation stage")
        slots = {
            action.slot
            for ordinal in range(context.total)
            if (action := context.action(ordinal)).after is not None
        }
        with (
            private._owner() as owner,
            private._generation(owner, b"0", generation) as stage,
        ):
            _members(stage, slots)


def _cancel_reason(error: StoreError | ContentError | OSError) -> PauseReason:
    if (isinstance(error, StoreError) and error.code == "RecoveryRequired") or (
        isinstance(error, ContentError) and error.code is Code.INTEGRITY
    ):
        return PauseReason.PAIR_UNVERIFIED
    return _reason(error)


class RestoreCancelledReader(RestoreCompletedReader):
    """Read the historical cancellation under its original key."""

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _CancelledReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_cancelled(
        self, space: WorkspaceId, key: bytes
    ) -> CancellationResult | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            context = _lookup(metadata, db, space, key)
            return None if context is None else _read_cancelled(db, context)


class RestoreCancelledStore(RestoreCompletedStore):
    """Release Prepared ownership only after requalifying the unmoved restore."""

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _CancelledWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_CancelledWriterMetadata.open(path, repository, timeout=timeout))

    def cancel_restore(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> CancellationResult:
        """Cancel an unmoved Prepared restore or pause after confirmation."""
        return self._cancel(space, key, expected_serial, resume=False)

    def resume_cancellation(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        """Requalify a paused Prepared restore without performing file moves."""
        return self._cancel(space, key, expected_serial, resume=True).operation

    def _cancellation_projection(
        self, context: _Application
    ) -> tuple[StageInputs, NativeKey] | None:
        return None

    def _cancel(
        self, space: WorkspaceId, key: bytes, expected_serial: int, *, resume: bool
    ) -> CancellationResult:
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                current = context.operation
                published = _read_cancelled(db, context)
                replay = (
                    _at_serial(db, current, expected_serial + 1)
                    if expected_serial < current.progress.serial
                    else None
                )
                origin = current.progress.phase
                other_roots: tuple[SnapshotId, ...] = ()
                if replay is None:
                    eligible = (
                        current.progress.action is OperationAction.CANCEL_PAUSE
                        if resume
                        else origin is OperationPhase.PREPARED
                        or origin in _AFTER_CONFIRMATION
                    )
                    if (
                        current.progress.serial != expected_serial
                        or current.progress.action
                        in (
                            OperationAction.RECOVERY_MATERIALIZE,
                            OperationAction.RECOVERY_COMMIT_RESUME,
                            OperationAction.RECOVERY_COMMIT,
                            OperationAction.RECOVERY_COMPLETE_RESUME,
                        )
                        or not eligible
                    ):
                        raise StoreError(
                            "Stale", "Cancel needs the exact active restore serial"
                        )
                    if context.started is None:
                        other_roots = tuple(
                            SnapshotId(root)
                            for (root,) in db.execute(
                                """SELECT DISTINCT working FROM restore_retention
                                   WHERE operation=? AND working!=?""",
                                (
                                    current.identity.raw,
                                    context.inputs.checkpoint.working.raw,
                                ),
                            )
                        )

            if replay is not None:
                action = replay.progress.action
                eligible = (
                    action is OperationAction.CANCEL_RESUME
                    if resume
                    else action
                    in (OperationAction.CANCEL, OperationAction.CANCEL_PAUSE)
                    or replay.progress.reason is PauseReason.CANCEL_REQUESTED
                )
                if not eligible:
                    raise StoreError(
                        "Stale", "original serial has a different transition"
                    )
                self._seal_replay()
                if action is OperationAction.CANCEL:
                    assert published is not None
                    return published
                return CancellationResult(replay, None)

            if origin in _AFTER_CONFIRMATION:
                outcome = _event(
                    context,
                    _AFTER_CONFIRMATION[origin],
                    OperationPhase.PAUSED,
                    PauseReason.CANCEL_REQUESTED,
                )
            else:
                outcome = _event(
                    context,
                    OperationAction.CANCEL_RESUME if resume else OperationAction.CANCEL,
                    OperationPhase.PREPARED if resume else OperationPhase.CANCELLED,
                )
                try:
                    _verify_unmoved(
                        metadata,
                        context,
                        other_roots,
                        self._cancellation_projection(context),
                    )
                except (StoreError, ContentError, OSError) as error:
                    if resume:
                        raise
                    outcome = _event(
                        context,
                        OperationAction.CANCEL_PAUSE,
                        OperationPhase.PAUSED,
                        _cancel_reason(error),
                    )
            with metadata._transaction("restore-cancel") as db:
                _equal(metadata, db, space, key, context)
                if outcome.progress.phase is OperationPhase.CANCELLED:
                    db.execute(
                        "INSERT INTO restore_cancelled VALUES(?,?,?,?,?)",
                        (
                            current.identity.raw,
                            *_projection(context, outcome.progress.serial),
                        ),
                    )
                _append(db, outcome)
                result = _read_cancelled(db, replace(context, operation=outcome))
            return CancellationResult(outcome, None) if result is None else result
