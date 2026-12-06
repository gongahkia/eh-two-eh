"""Publish an already verified restore to the Space's history."""

import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, Self

from . import restore_committed_schema
from .attachment_reader import _AttachmentMetadata
from .detached_store import SpaceState
from .errors import ContentError
from .identities import CaptureId, RepositoryId, WorkspaceId
from .object_files import StoreError
from .private_store import MAX_SEQUENCE, Capture, _key, _workspace_id
from .restore_applying_store import _Application, _equal, _lookup, _ProofRow, _required
from .restore_materialized_store import (
    RestoreMaterializedReader,
    RestoreMaterializedStore,
    _coverage,
    _event,
    _load_materialized,
    _MaterializedReaderMetadata,
    _MaterializedRow,
    _MaterializedWriterMetadata,
    _read_materialized,
    _reason,
    _verify_closures,
)
from .restore_operation_progress import OperationAction, OperationPhase, PauseReason
from .restore_operation_store import RestoreOperation, _append, _at_serial
from .restore_prepared_store import _check_reserved, _expected_serial


@dataclass(frozen=True)
class RestoreReceipt:
    target: Capture
    safety: Capture | None
    version: int
    recovery: Capture | None = None

    @property
    def label(self) -> Literal["Switched"]:
        return "Switched"


@dataclass(frozen=True)
class CommitResult:
    operation: RestoreOperation
    receipt: RestoreReceipt | None


class _CommittedReaderMetadata(_MaterializedReaderMetadata):
    profile = restore_committed_schema.PROFILE
    _marker_prefix = restore_committed_schema.MARKER
    _expected_schema = staticmethod(restore_committed_schema.expected_schema)


class _CommittedWriterMetadata(_MaterializedWriterMetadata):
    profile = restore_committed_schema.PROFILE
    _marker_prefix = restore_committed_schema.MARKER
    _expected_schema = staticmethod(restore_committed_schema.expected_schema)
    _install_schema = staticmethod(restore_committed_schema.install)


def _read_committed(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    context: _Application,
    materialized: _MaterializedRow | None,
) -> CommitResult | None:
    op = context.operation
    row = db.execute(
        """SELECT serial,proof,space,key,target_seq,target_state,safety_seq,version
           FROM restore_committed WHERE operation=?""",
        (op.identity.raw,),
    ).fetchone()
    switched = op.progress.action in (
        OperationAction.COMMIT,
        OperationAction.COMPLETE_PAUSE,
        OperationAction.COMPLETE_RESUME,
        OperationAction.COMPLETE,
    )
    if row is None:
        if switched:
            raise StoreError("InvalidStore", "Committed operation lacks its result")
        return None
    intent = op.plan.intent
    selected, selected_state = intent.committed_cursor
    reserved = context.prepared.reserved_sequence
    if (
        materialized is None
        or not switched
        or not 0 < row[0] <= op.progress.serial
        or row[1:]
        != (
            materialized.digest,
            intent.workspace.raw,
            op.plan.key,
            selected.sequence,
            selected_state.raw,
            reserved,
            intent.version + 1,
        )
    ):
        raise StoreError(
            "InvalidStore", "Committed result differs from the exact Materialized Plan"
        )
    committed = _at_serial(db, op, row[0])
    if committed.progress.action is not OperationAction.COMMIT:
        raise StoreError(
            "InvalidStore", "restore result lacks the original switch event"
        )
    target = metadata._capture(db, selected)
    safety = None
    if reserved is not None:
        safety = metadata._capture(db, CaptureId(intent.workspace, reserved))
        origin = db.execute(
            "SELECT restore_operation,key FROM save WHERE space=? AND seq=?",
            (intent.workspace.raw, reserved),
        ).fetchone()
        if (
            origin != (op.identity.raw, None)
            or safety.parent != intent.source
            or safety.snapshot != context.inputs.checkpoint.working
        ):
            raise StoreError(
                "InvalidStore", "safety Save differs from its restore reservation"
            )
    return CommitResult(committed, RestoreReceipt(target, safety, row[-1]))


def _verify_commit(
    metadata: _AttachmentMetadata,
    context: _Application,
    materialized: _MaterializedRow,
    pairs: tuple[_ProofRow, ...],
) -> None:
    _check_reserved(context.state, context.inputs, context.prepared)
    record = _load_materialized(metadata, context, materialized, pairs)
    assert record.proof is not None
    _verify_closures(metadata, context, pairs)
    metadata._verify(record.proof.retained_state)


def _recheck(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    space: WorkspaceId,
    key: bytes,
    context: _Application,
    materialized: _MaterializedRow,
) -> None:
    _equal(metadata, db, space, key, context)
    if _read_materialized(db, context) != materialized:
        raise StoreError("Stale", "Materialized proof changed before publication")


class RestoreCommittedReader(RestoreMaterializedReader):
    """Inspect the durable result under the original restore key."""

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _CommittedReaderMetadata.open(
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
            return _read_committed(
                metadata, db, context, _read_materialized(db, context)
            )


class RestoreCommittedStore(RestoreMaterializedStore):
    """Switch to the exact target Save and publish history in one transaction."""

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _CommittedWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_CommittedWriterMetadata.open(path, repository, timeout=timeout))

    def commit_restore(
        self,
        space: WorkspaceId,
        *,
        key: bytes,
        expected_serial: int,
    ) -> CommitResult:
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                current = context.operation
                proof = _read_materialized(db, context)
                published = _read_committed(metadata, db, context, proof)
                replay = (
                    _at_serial(db, current, expected_serial + 1)
                    if expected_serial < current.progress.serial
                    else None
                )
                pairs: tuple[_ProofRow, ...] = ()
                if replay is not None:
                    if (
                        replay.progress.action
                        not in (
                            OperationAction.COMMIT,
                            OperationAction.COMMIT_PAUSE,
                        )
                        or replay.progress.reason is PauseReason.CANCEL_REQUESTED
                    ):
                        raise StoreError(
                            "Stale", "original serial has a different transition"
                        )
                elif (
                    current.progress.serial != expected_serial
                    or current.progress.phase is not OperationPhase.MATERIALIZED
                    or proof is None
                ):
                    raise StoreError(
                        "Stale", "Committed needs the exact Materialized serial"
                    )
                else:
                    pairs = _coverage(db, context, materialized=True)
            if replay is not None:
                self._seal_replay()
                if replay.progress.action is OperationAction.COMMIT:
                    assert published is not None
                    return published
                return CommitResult(replay, None)

            assert proof is not None
            intent = current.plan.intent
            selected, selected_state = intent.committed_cursor
            outcome = _event(context, OperationAction.COMMIT, OperationPhase.COMMITTED)
            if intent.version == MAX_SEQUENCE:
                raise StoreError("Exhausted", "Space version exhausted")
            try:
                _verify_commit(metadata, context, proof, pairs)
            except (StoreError, ContentError, OSError) as error:
                outcome = _event(
                    context,
                    OperationAction.COMMIT_PAUSE,
                    OperationPhase.PAUSED,
                    _reason(error),
                )
            with metadata._transaction("restore-commit") as db:
                _recheck(metadata, db, space, key, context, proof)
                if outcome.progress.phase is OperationPhase.COMMITTED:
                    db.execute(
                        "INSERT INTO restore_committed VALUES(?,?,?,?,?,?,?,?,?)",
                        (
                            current.identity.raw,
                            outcome.progress.serial,
                            proof.digest,
                            space.raw,
                            key,
                            selected.sequence,
                            selected_state.raw,
                            context.prepared.reserved_sequence,
                            intent.version + 1,
                        ),
                    )
                _append(db, outcome)
                if outcome.progress.phase is OperationPhase.COMMITTED:
                    result = _read_committed(
                        metadata, db, replace(context, operation=outcome), proof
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
                            "InvalidStore", "restore result and Space switch differ"
                        )
                else:
                    result = CommitResult(outcome, None)
            return result

    def resume_commit(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        """Requalify the Materialized proof and Space behind a publication pause."""
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                current = context.operation
                replay = (
                    _at_serial(db, current, expected_serial + 1)
                    if expected_serial < current.progress.serial
                    else None
                )
                if replay is None and (
                    current.progress.serial != expected_serial
                    or current.progress.action is not OperationAction.COMMIT_PAUSE
                ):
                    raise StoreError(
                        "Stale", "resume needs the current publication pause"
                    )
                proof = _read_materialized(db, context)
                pairs = (
                    _coverage(db, context, materialized=True) if replay is None else ()
                )
            if replay is not None:
                if replay.progress.action is not OperationAction.COMMIT_RESUME:
                    raise StoreError(
                        "Stale", "original serial has a different transition"
                    )
                self._seal_replay()
                return replay
            assert proof is not None
            outcome = _event(
                context, OperationAction.COMMIT_RESUME, OperationPhase.MATERIALIZED
            )
            _verify_commit(metadata, context, proof, pairs)
            with metadata._transaction("restore-commit") as db:
                _recheck(metadata, db, space, key, context, proof)
                _append(db, outcome)
            return outcome
