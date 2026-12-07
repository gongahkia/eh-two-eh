"""Verify the retained originals and release the Space under the original key."""

import secrets
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, Self

from . import codec, restore_completed_schema
from .attachment_control import NativeKey
from .attachment_reader import _AttachmentMetadata
from .attachment_writer import _WritableMetadata
from .errors import ContentError
from .identities import CaptureId, RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError
from .private_store import MAX_SEQUENCE, _key, _workspace_id
from .restore_applying_store import (
    _Application,
    _confirmed_projection,
    _lookup,
    _ProofRow,
    _required,
)
from .restore_committed_store import (
    CommitResult,
    RestoreCommittedReader,
    RestoreCommittedStore,
    RestoreReceipt,
    _CommittedReaderMetadata,
    _CommittedWriterMetadata,
    _read_committed,
    _recheck,
)
from .restore_materialized_native import MaterializationProblem, NativeMaterialization
from .restore_materialized_store import (
    _actions,
    _coverage,
    _event,
    _load_materialized,
    _MaterializedRow,
    _read_materialized,
    _reason,
    _verify_closures,
)
from .restore_operation_progress import OperationAction, OperationPhase, PauseReason
from .restore_operation_store import RestoreOperation, _append, _at_serial
from .restore_prepared_store import _expected_serial


@dataclass(frozen=True)
class CompletionReceipt:
    switched: RestoreReceipt
    generation: NativeKey
    retained_state: SnapshotId
    earlier_stage: NativeKey | None = None
    earlier_retained_state: SnapshotId | None = None
    updated_save: CaptureId | None = None

    @property
    def label(self) -> Literal["Done"]:
        return "Done"


@dataclass(frozen=True)
class CompletionResult:
    operation: RestoreOperation
    receipt: CompletionReceipt | None


class _CompletedReaderMetadata(_CommittedReaderMetadata):
    profile = restore_completed_schema.PROFILE
    _marker_prefix = restore_completed_schema.MARKER
    _expected_schema = staticmethod(restore_completed_schema.expected_schema)


class _CompletedWriterMetadata(_CommittedWriterMetadata):
    profile = restore_completed_schema.PROFILE
    _marker_prefix = restore_completed_schema.MARKER
    _expected_schema = staticmethod(restore_completed_schema.expected_schema)
    _install_schema = staticmethod(restore_completed_schema.install)
    _active_owner = "restore_active_owner"


def _read_completed(
    db: sqlite3.Connection,
    context: _Application,
    materialized: _MaterializedRow | None,
    switched: CommitResult | None,
) -> CompletionResult | None:
    operation = context.operation
    row = db.execute(
        """SELECT serial,committed_serial,generation,retained
           FROM restore_completed WHERE operation=?""",
        (operation.identity.raw,),
    ).fetchone()
    done = operation.progress.phase is OperationPhase.COMPLETED
    if row is None:
        if done:
            raise StoreError(
                "InvalidStore", "Completed operation lacks final retention"
            )
        return None
    stage = context.prepared.staged.stage
    if (
        not done
        or materialized is None
        or switched is None
        or switched.receipt is None
        or row
        != (
            operation.progress.serial,
            switched.operation.progress.serial,
            codec.encode(stage.value()),
            materialized.retained,
        )
    ):
        raise StoreError(
            "InvalidStore", "final retention differs from the exact restore"
        )
    return CompletionResult(
        operation,
        CompletionReceipt(
            switched.receipt,
            stage,
            SnapshotId(row[-1]),
            updated_save=_read_update_result(db, context),
        ),
    )


def _read_update_result(
    db: sqlite3.Connection, context: _Application
) -> CaptureId | None:
    intent = context.operation.plan.intent
    if intent.accepted is None:
        return None
    sequence = intent.next_sequence
    if context.prepared.reserved_sequence is not None and sequence is not None:
        sequence += 1
    row = db.execute(
        """SELECT r.space,r.save,s.parent,s.snapshot FROM restore_update_result r
           JOIN save s ON s.space=r.space AND s.seq=r.save AND s.key=r.key
           WHERE r.operation=?""",
        (context.operation.identity.raw,),
    ).fetchone()
    if sequence is None or row != (
        intent.workspace.raw,
        sequence,
        intent.source.sequence,
        context.inputs.checkpoint.target.raw,
    ):
        raise StoreError(
            "InvalidStore", "completed checkout update lacks its exact Save"
        )
    return CaptureId(intent.workspace, sequence)


def _finish_update(
    metadata: _WritableMetadata, db: sqlite3.Connection, context: _Application
) -> None:
    intent = context.operation.plan.intent
    target = context.inputs.checkpoint.target
    state = metadata._state(db, intent.workspace)
    assert state.next_sequence is not None
    # A completed update starts a new Save even if its bytes match the old Save.
    # The two Saves can be shared against different accepted records.
    key = b"yeokcham/checkout-update\0" + secrets.token_bytes(32)
    db.execute(
        "INSERT INTO restore_update_result VALUES(?,?,?,?)",
        (
            context.operation.identity.raw,
            intent.workspace.raw,
            state.next_sequence,
            key,
        ),
    )
    metadata._insert_pending(db, state, key, target)
    db.execute(
        """UPDATE save_request SET state='completed',changed=1,result_seq=?,result_version=?
           WHERE space=? AND key=?""",
        (state.next_sequence, state.version + 1, intent.workspace.raw, key),
    )


def _verify_completion(
    metadata: _AttachmentMetadata,
    context: _Application,
    materialized: _MaterializedRow,
    switched: RestoreReceipt,
    pairs: tuple[_ProofRow, ...],
    other_working_roots: tuple[SnapshotId, ...],
) -> None:
    reserve = context.prepared.reserved_sequence
    next_sequence = (
        context.operation.plan.intent.next_sequence
        if reserve is None
        else (None if reserve == MAX_SEQUENCE - 1 else reserve + 1)
    )
    if (context.state.version, context.state.cursor, context.state.next_sequence) != (
        switched.version,
        switched.target.identity,
        next_sequence,
    ):
        raise StoreError("Stale", "Switched Space changed before final retention")
    _load_materialized(metadata, context, materialized, pairs)
    _verify_closures(metadata, context, pairs)
    metadata._verify(SnapshotId(materialized.retained))
    for root in other_working_roots:
        metadata._verify(root)
    try:
        native = NativeMaterialization(
            metadata,
            context.inputs,
            context.prepared.staged,
            retained_only=True,
            physical=_confirmed_projection(metadata, context),
        )
    except StoreError as error:
        if error.code != "RecoveryRequired":
            raise
        raise MaterializationProblem("retention", str(error)) from error
    native.verify_retention(_actions(context))


class RestoreCompletedReader(RestoreCommittedReader):
    """Inspect the durable Done receipt under the original restore key."""

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _CompletedReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_completed(
        self, space: WorkspaceId, key: bytes
    ) -> CompletionResult | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            context = _lookup(metadata, db, space, key)
            if context is None:
                return None
            proof = _read_materialized(db, context)
            switched = _read_committed(metadata, db, context, proof)
            return _read_completed(db, context, proof, switched)


class RestoreCompletedStore(RestoreCommittedStore):
    """Record final retention, transfer pins and release the Space atomically."""

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _CompletedWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_CompletedWriterMetadata.open(path, repository, timeout=timeout))

    def complete_restore(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> CompletionResult:
        return self._finish(space, key, expected_serial, resume=False)

    def resume_completion(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        """Requalify retained originals and return to Switched after a Done pause."""
        return self._finish(space, key, expected_serial, resume=True).operation

    def _finish(
        self, space: WorkspaceId, key: bytes, expected_serial: int, *, resume: bool
    ) -> CompletionResult:
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                current = context.operation
                proof = _read_materialized(db, context)
                switched = _read_committed(metadata, db, context, proof)
                published = _read_completed(db, context, proof, switched)
                replay = (
                    _at_serial(db, current, expected_serial + 1)
                    if expected_serial < current.progress.serial
                    else None
                )
                if replay is None:
                    eligible = (
                        current.progress.action is OperationAction.COMPLETE_PAUSE
                        if resume
                        else current.progress.phase is OperationPhase.COMMITTED
                    )
                    if (
                        current.progress.serial != expected_serial
                        or not eligible
                        or proof is None
                    ):
                        raise StoreError(
                            "Stale", "Done needs the exact Switched or pause serial"
                        )
                    pairs = _coverage(db, context, materialized=True)
                    other_working_roots = tuple(
                        SnapshotId(row[0])
                        for row in db.execute(
                            """SELECT DISTINCT working FROM restore_retention
                               WHERE operation=? AND working!=?""",
                            (
                                current.identity.raw,
                                context.inputs.checkpoint.working.raw,
                            ),
                        )
                    )
            if replay is not None:
                allowed = (
                    (OperationAction.COMPLETE_RESUME,)
                    if resume
                    else (OperationAction.COMPLETE, OperationAction.COMPLETE_PAUSE)
                )
                if (
                    replay.progress.action not in allowed
                    or replay.progress.reason is PauseReason.CANCEL_REQUESTED
                ):
                    raise StoreError(
                        "Stale", "original serial has a different transition"
                    )
                self._seal_replay()
                if replay.progress.action is OperationAction.COMPLETE:
                    assert published is not None
                    return published
                return CompletionResult(replay, None)

            assert (
                proof is not None
                and switched is not None
                and switched.receipt is not None
            )
            outcome = _event(
                context,
                OperationAction.COMPLETE_RESUME if resume else OperationAction.COMPLETE,
                OperationPhase.COMMITTED if resume else OperationPhase.COMPLETED,
            )
            try:
                _verify_completion(
                    metadata,
                    context,
                    proof,
                    switched.receipt,
                    pairs,
                    other_working_roots,
                )
            except (StoreError, ContentError, OSError) as error:
                if resume:
                    raise
                outcome = _event(
                    context,
                    OperationAction.COMPLETE_PAUSE,
                    OperationPhase.PAUSED,
                    _reason(error),
                )
            with metadata._transaction("restore-complete") as db:
                _recheck(metadata, db, space, key, context, proof)
                if _read_committed(metadata, db, context, proof) != switched:
                    raise StoreError(
                        "Stale", "Switched result changed before final retention"
                    )
                if outcome.progress.phase is OperationPhase.COMPLETED:
                    db.execute(
                        "INSERT INTO restore_completed VALUES(?,?,?,?,?)",
                        (
                            current.identity.raw,
                            outcome.progress.serial,
                            switched.operation.progress.serial,
                            codec.encode(context.prepared.staged.stage.value()),
                            proof.retained,
                        ),
                    )
                _append(db, outcome)
                if (
                    outcome.progress.phase is OperationPhase.COMPLETED
                    and current.plan.intent.accepted is not None
                ):
                    _finish_update(metadata, db, context)
                result = _read_completed(
                    db, replace(context, operation=outcome), proof, switched
                )
            return CompletionResult(outcome, None) if result is None else result
