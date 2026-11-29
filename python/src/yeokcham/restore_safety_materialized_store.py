"""Record Materialized for the exact completed Restore safety State generation."""

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self

from . import restore_safety_materialized_schema
from .attachment_reader import _AttachmentMetadata
from .errors import ContentError
from .identities import ContentId, RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_apply_control import AppliedPair, RestoreAction
from .restore_applying_store import (
    _Application,
    _equal,
    _load_pair,
    _lookup,
    _ProofRow,
    _publish_observation,
    _read_evidence,
    _required,
)
from .restore_materialized_control import (
    MaterializedProof,
    materialized_proof,
    retained_snapshot,
)
from .restore_materialized_native import MaterializationProblem, _survey_errors
from .restore_materialized_store import MaterializationResult, _event, _reason
from .restore_numbered_retention import verify_numbered_stages
from .restore_operation_progress import (
    OperationAction,
    OperationPhase,
    OperationProgress,
)
from .restore_operation_store import (
    RestoreOperation,
    _append,
    _at_serial,
    _lookup_operation,
)
from .restore_prepared_store import _expected_serial
from .restore_recovery_native import verify_recovery_retention
from .restore_recovery_store import (
    _latest_generation,
    _prior_evidence,
    _verify_recovery_pins,
)
from .restore_safety_action_native import safety_pair_stage_digest
from .restore_safety_action_store import _action, _attempt, _authority, _Checkpoint
from .restore_safety_materialized_native import (
    NativeSafetyMaterialization,
    SafetyInventories,
    acknowledged_inventories,
)
from .restore_safety_moves_store import (
    RestoreSafetyMovesReader,
    RestoreSafetyMovesStore,
    _SafetyMovesReaderMetadata,
    _SafetyMovesWriterMetadata,
)
from .restore_safety_native import safety_binding, safety_stage_digest
from .restore_safety_ready_store import SafetyReady, _read_ready
from .restore_safety_ready_store import _row as _ready_row
from .restore_staged_plan import (
    _observation_prefix,
    decode_observation,
    limit_fields,
)

_SUCCESS = OperationAction.RECOVERY_SAFETY_MATERIALIZE
_PAUSE = OperationAction.RECOVERY_SAFETY_MATERIALIZE_PAUSE
_RESUME = OperationAction.RECOVERY_SAFETY_MATERIALIZE_RESUME
_ACK = OperationAction.RECOVERY_SAFETY_ACK
_STARTS = (OperationAction.RECOVERY_SAFETY_READY, _ACK, _RESUME)


class _SafetyMaterializedReaderMetadata(_SafetyMovesReaderMetadata):
    profile = restore_safety_materialized_schema.PROFILE
    _marker_prefix = restore_safety_materialized_schema.MARKER
    _expected_schema = staticmethod(restore_safety_materialized_schema.expected_schema)


class _SafetyMaterializedWriterMetadata(_SafetyMovesWriterMetadata):
    profile = restore_safety_materialized_schema.PROFILE
    _marker_prefix = restore_safety_materialized_schema.MARKER
    _expected_schema = staticmethod(restore_safety_materialized_schema.expected_schema)
    _install_schema = staticmethod(restore_safety_materialized_schema.install)


@dataclass(frozen=True)
class _Coverage:
    ready: SafetyReady
    actions: tuple[RestoreAction, ...]
    checkpoints: tuple[_Checkpoint, ...]

    def links(self) -> tuple[tuple[int, bytes], ...]:
        return tuple(
            (checkpoint.pair.ordinal, checkpoint.pair.digest)
            for checkpoint in self.checkpoints
        )

    def proof(
        self, serial: int, retained: SnapshotId, observation: bytes
    ) -> MaterializedProof:
        intent = self.ready.plan.intent
        first, last = (
            (self.checkpoints[0].pair.serial, self.checkpoints[-1].pair.serial)
            if self.checkpoints
            else (serial, serial)
        )
        return materialized_proof(
            intent.operation,
            intent.identity,
            intent.result,
            retained,
            first,
            last,
            observation,
            tuple(digest for _, digest in self.links()),
            generation=intent.generation,
        )


@dataclass(frozen=True)
class _Record:
    generation: int
    serial: int
    intent: bytes
    state: bytes
    retained: bytes
    observation: bytes
    digest: bytes
    wire: bytes
    first_serial: int
    last_serial: int


def _record(db: sqlite3.Connection, context: _Application) -> _Record | None:
    row = db.execute(
        """SELECT generation,serial,intent,state,retained,observation,digest,wire,first_serial,last_serial
           FROM restore_safety_materialized WHERE operation=?""",
        (context.operation.identity.raw,),
    ).fetchone()
    if row is None:
        if context.operation.progress.action is _SUCCESS:
            raise StoreError(
                "InvalidStore", "Safety Materialized event lacks its proof"
            )
        return None
    record = _Record(*row)
    if (
        not 0 < record.serial <= context.operation.progress.serial
        or _at_serial(db, context.operation, record.serial).progress.action
        is not _SUCCESS
    ):
        raise StoreError("InvalidStore", "Safety Materialized proof lacks its event")
    return record


def _coverage(
    db: sqlite3.Connection,
    context: _Application,
    serial: int,
    *,
    materialized: bool = False,
) -> _Coverage:
    operation = context.operation.identity.raw
    generation = _latest_generation(db, context)
    published = db.execute(
        "SELECT serial,action_count FROM restore_safety_ready WHERE operation=? AND generation=?",
        (operation, generation),
    ).fetchone()
    if published is None or published[0] > serial:
        raise StoreError("Stale", "Safety Materialized needs the published generation")
    ready = _read_ready(db, context, published[0] - 1)
    if (
        ready is None
        or ready.plan.intent.generation != generation
        or len(ready.plan.intent.actions) != published[1]
    ):
        raise StoreError(
            "InvalidStore", "Safety publication differs from its confirmed action count"
        )
    actions = tuple(_action(ready, ordinal) for ordinal in range(published[1]))
    rows = db.execute(
        """SELECT p.ordinal,p.serial,p.digest,p.state,p.observation,p.wire,p.stage_observation,p.stage_digest,e.action
           FROM restore_safety_pair p JOIN restore_operation_event e USING(operation,serial)
           WHERE p.operation=? AND p.generation=? ORDER BY p.ordinal""",
        (operation, generation),
    ).fetchall()
    if len(rows) != len(actions):
        raise StoreError(
            "InvalidStore" if materialized or len(rows) > len(actions) else "Stale",
            "Safety Materialized requires every action to be acknowledged",
        )
    attempt = _attempt(db, context, generation)
    if actions:
        if attempt != _authority(ready):
            raise StoreError(
                "InvalidStore", "Safety acknowledgments lack their exact move authority"
            )
    elif attempt is not None:
        raise StoreError(
            "InvalidStore", "zero-action Safety generation has move authority"
        )
    last = published[0]
    checkpoints = []
    for ordinal, row in enumerate(rows):
        if row[0] != ordinal or not last < row[1] <= serial or row[8] != _ACK.value:
            raise StoreError(
                "InvalidStore",
                "Safety acknowledgment coverage differs from its ordinal or serial",
            )
        checkpoints.append(_Checkpoint(_ProofRow(*row[:6]), ContentId(row[6]), row[7]))
        last = row[1]
    coverage = _Coverage(ready, actions, tuple(checkpoints))
    if materialized:
        links = db.execute(
            """SELECT ordinal,digest FROM restore_safety_materialized_pair
               WHERE operation=? AND generation=? ORDER BY ordinal""",
            (operation, generation),
        ).fetchall()
        if tuple(links) != coverage.links():
            raise StoreError(
                "InvalidStore", "Safety Materialized lacks its exact pair references"
            )
    return coverage


def _load(
    metadata: _AttachmentMetadata,
    context: _Application,
    record: _Record,
    coverage: _Coverage,
) -> MaterializationResult:
    intent = coverage.ready.plan.intent
    retained, _ = retained_snapshot(coverage.actions)
    observation = _read_evidence(metadata, ContentId(record.observation))
    wire = decode_observation(observation, compact=context.inputs.compact_observation)
    proof = coverage.proof(record.serial - 1, retained, observation)
    if (
        (record.generation, record.intent, record.state, record.retained)
        != (intent.generation, intent.identity.raw, intent.result.raw, retained.raw)
        or wire[:6] != _observation_prefix(context.inputs, intent.result)
        or wire[9:11] != [0, limit_fields(context.inputs.limits)]
        or (record.first_serial, record.last_serial, record.digest, record.wire)
        != (proof.first_serial, proof.last_serial, proof.digest, proof.wire)
    ):
        raise StoreError(
            "InvalidStore",
            "Safety Materialized differs from its confirmed State or pairs",
        )
    outcome = replace(
        context.operation,
        progress=OperationProgress(
            record.serial, _SUCCESS, OperationPhase.MATERIALIZED
        ),
    )
    return MaterializationResult(outcome, proof)


def _verify_evidence(
    metadata: _AttachmentMetadata,
    context: _Application,
    coverage: _Coverage,
    predecessors: tuple[tuple[_ProofRow, ...], tuple[bytes, ...]],
) -> tuple[bytes, bytes, SafetyInventories]:
    plan = coverage.ready.plan
    intent = plan.intent
    final_state = (
        coverage.checkpoints[-1].pair.state
        if coverage.checkpoints
        else plan.draft.observed_state.raw
    )
    if final_state != intent.result.raw:
        raise StoreError(
            "InvalidStore",
            "acknowledged result differs from the confirmed safety State",
        )
    pairs, earlier = predecessors
    live, retained = _verify_recovery_pins(
        metadata,
        context,
        plan.draft,
        intent.generation,
        pairs,
        (*earlier, plan.staged_digest),
    )
    stage = _read_evidence(metadata, plan.staged_evidence)
    if safety_stage_digest(stage) != plan.staged_digest:
        raise StoreError(
            "InvalidStore", "Safety stage evidence differs from its digest"
        )
    metadata._verify(plan.staged_state)

    def history() -> Iterator[tuple[RestoreAction, AppliedPair, bytes]]:
        verified = {intent.result, plan.draft.observed_state}
        for action, checkpoint in zip(
            coverage.actions, coverage.checkpoints, strict=True
        ):
            proof = _load_pair(
                metadata,
                context,
                checkpoint.pair,
                action=action,
                generation=intent.generation,
            )
            if proof.state not in verified:
                metadata._verify(proof.state)
                verified.add(proof.state)
            stage_post = _read_evidence(metadata, checkpoint.stage)
            if safety_pair_stage_digest(stage_post) != checkpoint.stage_digest:
                raise StoreError(
                    "InvalidStore", "Safety pair stage evidence differs from its digest"
                )
            yield action, proof, stage_post

    inventories = acknowledged_inventories(metadata, plan, live, stage, history())
    return live, retained, inventories


def _verify(
    metadata: _AttachmentMetadata,
    context: _Application,
    coverage: _Coverage,
    predecessors: tuple[tuple[_ProofRow, ...], tuple[bytes, ...]],
    *,
    sync: bool,
) -> bytes:
    if context.operation.progress.action not in (
        OperationAction.RECOVERY_SAFETY_COMMIT,
        OperationAction.RECOVERY_SAFETY_COMPLETE,
        OperationAction.RECOVERY_SAFETY_COMPLETE_PAUSE,
        OperationAction.RECOVERY_SAFETY_COMPLETE_RESUME,
    ):
        context.check_recovery_space()
    plan = coverage.ready.plan
    intent = plan.intent
    live, retained, inventories = _verify_evidence(
        metadata, context, coverage, predecessors
    )
    verify_numbered_stages(metadata, context, plan.draft.retained_stages, sync=sync)
    older = verify_recovery_retention(
        metadata,
        context,
        plan.draft.stage_state,
        retained,
        sync=sync,
        allow_rebind=intent.generation == 1,
    )
    with _survey_errors("target"):
        native = NativeSafetyMaterialization(
            metadata,
            context.inputs,
            plan,
            live,
            inventories,
            physical=safety_binding(metadata, context, intent.generation, plan.stage),
        )
    observation = native.verify(intent.result, coverage.actions, sync=sync)
    verify_numbered_stages(metadata, context, plan.draft.retained_stages)
    if (
        verify_recovery_retention(
            metadata,
            context,
            plan.draft.stage_state,
            retained,
            sync=False,
            allow_rebind=intent.generation == 1,
        )
        != older
    ):
        raise MaterializationProblem(
            "retention", "earlier retained originals changed during Safety verification"
        )
    return observation


class RestoreSafetyMaterializedReader(RestoreSafetyMovesReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _SafetyMaterializedReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def _materialized(
        self,
        space: WorkspaceId,
        key: bytes,
        *,
        verify: bool,
    ) -> MaterializationResult | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader():
            with metadata._connection() as db:
                context = _lookup(metadata, db, space, key)
                record = None if context is None else _record(db, context)
                if record is not None:
                    assert context is not None
                    coverage = _coverage(
                        db, context, record.serial - 1, materialized=True
                    )
                    predecessors = (
                        _prior_evidence(db, context, record.generation)
                        if verify
                        else None
                    )
            if record is not None:
                assert context is not None
                result = _load(metadata, context, record, coverage)
                if predecessors is not None:
                    assert result.proof is not None
                    metadata._verify(result.proof.retained_state)
                    _verify(metadata, context, coverage, predecessors, sync=False)
                return result
        return super()._materialized(space, key, verify=verify)


class RestoreSafetyMaterializedStore(RestoreSafetyMovesStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _SafetyMaterializedWriterMetadata.initialize(
                path, repository, timeout=timeout
            )
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _SafetyMaterializedWriterMetadata.open(path, repository, timeout=timeout)
        )

    def _insert_ready(self, db: sqlite3.Connection, receipt: SafetyReady) -> None:
        db.execute(
            "INSERT INTO restore_safety_ready VALUES(?,?,?,?,?,?,?,?,?,?)",
            (*_ready_row(receipt), len(receipt.plan.intent.actions)),
        )

    def _safety_request(
        self,
        space: WorkspaceId,
        key: bytes,
        serial: int,
        actions: tuple[OperationAction, ...],
    ) -> bool:
        _workspace_id(space)
        _key(key)
        _expected_serial(serial)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            op = _lookup_operation(metadata, db, space, key)
            return (
                op is not None
                and serial <= op.progress.serial
                and _at_serial(db, op, serial).progress.action in actions
            )

    def materialize_restore(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> MaterializationResult:
        if self._safety_request(space, key, expected_serial, _STARTS):
            return self._materialize_safety(space, key, expected_serial, resume=False)
        return super().materialize_restore(
            space, key=key, expected_serial=expected_serial
        )

    def resume_materialization(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        if self._safety_request(space, key, expected_serial, (_PAUSE,)):
            return self._materialize_safety(
                space, key, expected_serial, resume=True
            ).operation
        return super().resume_materialization(
            space, key=key, expected_serial=expected_serial
        )

    def _materialize_safety(
        self,
        space: WorkspaceId,
        key: bytes,
        serial: int,
        *,
        resume: bool,
    ) -> MaterializationResult:
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                current = context.operation
                if serial < current.progress.serial:
                    replay = _at_serial(db, current, serial + 1)
                    allowed = (_RESUME,) if resume else (_SUCCESS, _PAUSE)
                    if replay.progress.action not in allowed:
                        raise StoreError(
                            "Stale", "original serial has a different transition"
                        )
                    record = (
                        _record(db, context)
                        if replay.progress.action is _SUCCESS
                        else None
                    )
                    if replay.progress.action is _SUCCESS:
                        if record is None or record.serial != serial + 1:
                            raise StoreError(
                                "InvalidStore",
                                "Safety Materialized replay lacks its proof",
                            )
                        coverage = _coverage(db, context, serial, materialized=True)
                else:
                    if (
                        current.progress.serial != serial
                        or current.progress.action
                        not in ((_PAUSE,) if resume else _STARTS)
                    ):
                        raise StoreError(
                            "Stale", "Safety Materialized needs the exact active serial"
                        )
                    replay = None
                    record = None
                    coverage = _coverage(db, context, serial)
                    predecessors = _prior_evidence(
                        db, context, coverage.ready.plan.intent.generation
                    )
            if replay is not None:
                self._seal_replay()
                return (
                    MaterializationResult(replay, None)
                    if record is None
                    else _load(metadata, context, record, coverage)
                )

            outcome = _event(
                context,
                _RESUME if resume else _SUCCESS,
                OperationPhase.RECOVERY if resume else OperationPhase.MATERIALIZED,
            )
            proof = None
            observation_id = None
            try:
                observation = _verify(
                    metadata, context, coverage, predecessors, sync=not resume
                )
                if not resume:
                    retained, objects = retained_snapshot(coverage.actions)
                    metadata._publish(retained, objects.get)
                    observation_id = _publish_observation(metadata, observation)
                    proof = coverage.proof(serial, retained, observation)
            except (StoreError, ContentError, OSError) as error:
                if resume:
                    raise
                outcome = _event(context, _PAUSE, OperationPhase.PAUSED, _reason(error))
            with metadata._transaction("restore-safety-materialized") as db:
                _equal(metadata, db, space, key, context)
                if proof is not None and observation_id is not None:
                    operation, intent = current.identity.raw, coverage.ready.plan.intent
                    db.executemany(
                        "INSERT INTO restore_safety_materialized_pair VALUES(?,?,?,?)",
                        (
                            (operation, intent.generation, ordinal, digest)
                            for ordinal, digest in coverage.links()
                        ),
                    )
                    db.execute(
                        "INSERT INTO restore_safety_materialized VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            operation,
                            intent.generation,
                            outcome.progress.serial,
                            intent.identity.raw,
                            proof.state.raw,
                            proof.retained_state.raw,
                            observation_id.raw,
                            proof.digest,
                            proof.wire,
                            proof.first_serial,
                            proof.last_serial,
                        ),
                    )
                _append(db, outcome)
            return MaterializationResult(outcome, proof)
