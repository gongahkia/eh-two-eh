"""Record final retention for both Safety stages and release the Space."""

import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Self

from . import codec, restore_safety_done_schema
from .attachment_reader import _AttachmentMetadata
from .detached_store import SpaceState
from .errors import ContentError
from .identities import RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_applying_store import (
    _Application,
    _equal,
    _lookup,
    _ProofRow,
    _publish_observation,
    _required,
)
from .restore_committed_store import CommitResult
from .restore_completed_store import CompletionReceipt, CompletionResult
from .restore_keep_done_store import _pins, _verify_pin_roots
from .restore_materialized_store import _event, _reason
from .restore_numbered_retention import verify_numbered_stages
from .restore_operation_progress import OperationAction, OperationPhase
from .restore_operation_store import RestoreOperation, _append, _at_serial
from .restore_recovery_native import stage_digest
from .restore_recovery_store import _prior_evidence
from .restore_safety_done_native import numbered_digest, verify_stages
from .restore_safety_materialized_store import (
    _Coverage,
    _coverage,
    _load,
    _Record,
    _record,
    _verify_evidence,
)
from .restore_safety_switched_store import (
    RestoreSafetySwitchedReader,
    RestoreSafetySwitchedStore,
    _read_switch,
    _SafetySwitchedReaderMetadata,
    _SafetySwitchedWriterMetadata,
)

_DONE = OperationAction.RECOVERY_SAFETY_COMPLETE
_PAUSE = OperationAction.RECOVERY_SAFETY_COMPLETE_PAUSE
_RESUME = OperationAction.RECOVERY_SAFETY_COMPLETE_RESUME
_STARTS = (OperationAction.RECOVERY_SAFETY_COMMIT, _RESUME)
_NUMBERED_EVIDENCE = "safety-done-numbered-evidence"
_EARLIER_EVIDENCE = "safety-done-earlier-evidence"


class _SafetyDoneReaderMetadata(_SafetySwitchedReaderMetadata):
    profile = restore_safety_done_schema.PROFILE
    _marker_prefix = restore_safety_done_schema.MARKER
    _expected_schema = staticmethod(restore_safety_done_schema.expected_schema)


class _SafetyDoneWriterMetadata(_SafetySwitchedWriterMetadata):
    profile = restore_safety_done_schema.PROFILE
    _marker_prefix = restore_safety_done_schema.MARKER
    _expected_schema = staticmethod(restore_safety_done_schema.expected_schema)
    _install_schema = staticmethod(restore_safety_done_schema.install)


def _final_scope(
    context: _Application,
    record: _Record,
    coverage: _Coverage,
    switched: CommitResult,
    serial: int,
) -> tuple[object, ...]:
    plan = coverage.ready.plan
    numbered_prior = (
        coverage.checkpoints[-1].stage_digest
        if coverage.checkpoints
        else plan.staged_digest
    )
    return (
        context.operation.identity.raw,
        record.generation,
        serial,
        switched.operation.progress.serial,
        codec.encode(plan.stage.value()),
        record.retained,
        numbered_prior,
        codec.encode(context.prepared.staged.stage.value()),
        plan.draft.stage_state.raw,
        plan.draft.stage_digest,
    )


def _read_done(
    db: sqlite3.Connection,
    context: _Application,
    record: _Record,
    coverage: _Coverage,
    switched: CommitResult | None,
) -> CompletionResult | None:
    op = context.operation
    row = db.execute(
        """SELECT operation,generation,serial,committed_serial,numbered_stage,numbered_retained,numbered_prior,
                  earlier_stage,earlier_retained,earlier_prior
           FROM restore_safety_completed WHERE operation=?""",
        (op.identity.raw,),
    ).fetchone()
    if row is None:
        if op.progress.action is _DONE:
            raise StoreError("InvalidStore", "Safety Done lacks its final retention")
        return None
    if (
        op.progress.action is not _DONE
        or switched is None
        or switched.receipt is None
        or row != _final_scope(context, record, coverage, switched, op.progress.serial)
        or _at_serial(db, op, op.progress.serial - 1).progress.action not in _STARTS
    ):
        raise StoreError(
            "InvalidStore",
            "Safety final retention differs from its Switched generation",
        )
    return CompletionResult(
        op,
        CompletionReceipt(
            switched.receipt,
            coverage.ready.plan.stage,
            SnapshotId(record.retained),
            earlier_stage=context.prepared.staged.stage,
            earlier_retained_state=coverage.ready.plan.draft.stage_state,
        ),
    )


def _verify(
    metadata: _AttachmentMetadata,
    context: _Application,
    record: _Record,
    coverage: _Coverage,
    switched: CommitResult,
    predecessors: tuple[tuple[_ProofRow, ...], tuple[bytes, ...]],
    roots: tuple[tuple[str, bytes], ...],
) -> tuple[bytes, bytes]:
    assert switched.receipt is not None
    receipt = switched.receipt
    if context.state != SpaceState(
        context.state.workspace,
        receipt.version,
        receipt.target.identity,
        context.expected_next,
    ):
        raise StoreError(
            "Stale", "Switched Space changed before Safety final retention"
        )
    materialized = _load(metadata, context, record, coverage)
    assert materialized.proof is not None
    retained = materialized.proof.retained_state
    metadata._verify(retained)
    live, earlier, inventories = _verify_evidence(
        metadata, context, coverage, predecessors
    )

    checkpoint = context.inputs.checkpoint
    plan = coverage.ready.plan
    pairs = predecessors[0]
    states = {
        checkpoint.baseline.raw,
        checkpoint.target.raw,
        checkpoint.working.raw,
        record.retained,
        plan.draft.observed_state.raw,
        plan.draft.stage_state.raw,
        plan.staged_state.raw,
        *(pair.state for pair in pairs),
        *(item.pair.state for item in coverage.checkpoints),
    }
    contents = {
        record.observation,
        plan.draft.observation.raw,
        plan.draft.stage_evidence.raw,
        plan.staged_evidence.raw,
        *(pair.observation for pair in pairs),
        *(item.pair.observation for item in coverage.checkpoints),
        *(item.stage.raw for item in coverage.checkpoints),
    }
    _verify_pin_roots(metadata, roots, states, contents)
    verify_numbered_stages(metadata, context, plan.draft.retained_stages, sync=True)
    final = verify_stages(
        metadata, context, coverage, retained, live, earlier, inventories
    )
    verify_numbered_stages(metadata, context, plan.draft.retained_stages)
    return final


class RestoreSafetyDoneReader(RestoreSafetySwitchedReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _SafetyDoneReaderMetadata.open(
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
            record = _record(db, context)
            if record is not None:
                coverage = _coverage(db, context, record.serial - 1, materialized=True)
                switched = _read_switch(metadata, db, context, record, coverage)
                return _read_done(db, context, record, coverage, switched)
        return super().inspect_completed(space, key)


class RestoreSafetyDoneStore(RestoreSafetySwitchedStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _SafetyDoneWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_SafetyDoneWriterMetadata.open(path, repository, timeout=timeout))

    def complete_restore(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> CompletionResult:
        if self._safety_request(space, key, expected_serial, _STARTS):
            return self._complete_safety(space, key, expected_serial, resume=False)
        return super().complete_restore(space, key=key, expected_serial=expected_serial)

    def resume_completion(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        if self._safety_request(space, key, expected_serial, (_PAUSE,)):
            return self._complete_safety(
                space, key, expected_serial, resume=True
            ).operation
        return super().resume_completion(
            space, key=key, expected_serial=expected_serial
        )

    def _complete_safety(
        self,
        space: WorkspaceId,
        key: bytes,
        serial: int,
        *,
        resume: bool,
    ) -> CompletionResult:
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                current = context.operation
                record = _record(db, context)
                if record is None:
                    raise StoreError("Stale", "Safety Done needs a Materialized proof")
                coverage = _coverage(db, context, record.serial - 1, materialized=True)
                switched = _read_switch(metadata, db, context, record, coverage)
                if switched is None or switched.receipt is None:
                    raise StoreError(
                        "Stale", "Safety Done needs the exact Switched receipt"
                    )
                if serial < current.progress.serial:
                    replay = _at_serial(db, current, serial + 1)
                    allowed = (_RESUME,) if resume else (_DONE, _PAUSE)
                    if replay.progress.action not in allowed:
                        raise StoreError(
                            "Stale", "original serial has a different transition"
                        )
                    if replay.progress.action is _DONE:
                        published = _read_done(db, context, record, coverage, switched)
                        if published is None or published.operation != replay:
                            raise StoreError(
                                "InvalidStore", "Safety Done replay lacks its receipt"
                            )
                    else:
                        published = CompletionResult(replay, None)
                else:
                    if (
                        current.progress.serial != serial
                        or current.progress.action
                        not in ((_PAUSE,) if resume else _STARTS)
                    ):
                        raise StoreError(
                            "Stale",
                            "Safety Done needs the exact Switched or pause serial",
                        )
                    predecessors = _prior_evidence(db, context, record.generation)
                    roots = _pins(db, context)
                    published = None
            if published is not None:
                self._seal_replay()
                return published

            outcome = _event(
                context,
                _RESUME if resume else _DONE,
                OperationPhase.COMMITTED if resume else OperationPhase.COMPLETED,
            )
            retention = None
            try:
                numbered, earlier = _verify(
                    metadata, context, record, coverage, switched, predecessors, roots
                )
                if not resume:
                    retention = (
                        _publish_observation(metadata, numbered).raw,
                        numbered_digest(numbered),
                        _publish_observation(metadata, earlier).raw,
                        stage_digest(earlier),
                    )
            except (StoreError, ContentError, OSError) as error:
                if resume:
                    raise
                outcome = _event(context, _PAUSE, OperationPhase.PAUSED, _reason(error))

            with metadata._transaction("restore-safety-done") as db:
                _equal(metadata, db, space, key, context)
                if (
                    _record(db, context) != record
                    or _read_switch(metadata, db, context, record, coverage) != switched
                    or _pins(db, context) != roots
                ):
                    raise StoreError(
                        "Stale", "Safety switch or pins changed before Done"
                    )
                if retention is None:
                    _append(db, outcome)
                    return CompletionResult(outcome, None)
                db.execute(
                    "INSERT INTO restore_safety_completed VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        *_final_scope(
                            context, record, coverage, switched, outcome.progress.serial
                        ),
                        *retention,
                    ),
                )
                _append(db, outcome)
                published = _read_done(
                    db, replace(context, operation=outcome), record, coverage, switched
                )
                pins = set(
                    db.execute(
                        "SELECT role,root FROM restore_completed_pin WHERE operation=?",
                        (current.identity.raw,),
                    )
                )
                expected = {
                    *roots,
                    (_NUMBERED_EVIDENCE, retention[0]),
                    (_EARLIER_EVIDENCE, retention[2]),
                }
                if (
                    published is None
                    or metadata._state(db, space) != context.state
                    or pins != expected
                    or db.execute(
                        "SELECT 1 FROM restore_active_owner WHERE space=?", (space.raw,)
                    ).fetchone()
                    is not None
                ):
                    raise StoreError(
                        "InvalidStore", "Safety final retention, pins or release differ"
                    )
                return published
