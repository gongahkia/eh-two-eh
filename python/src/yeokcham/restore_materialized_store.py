"""Commit whole-target and retained-original proof under the original restore key."""

import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self

from . import content, restore_materialized_schema
from .attachment_reader import _AttachmentMetadata
from .errors import ContentError
from .identities import ContentId, RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_apply_control import RestoreAction
from .restore_apply_native import ApplySyncError
from .restore_applying_store import (
    RestoreApplyingReader,
    RestoreApplyingStore,
    _Application,
    _ApplyingReaderMetadata,
    _ApplyingWriterMetadata,
    _confirmed_projection,
    _equal,
    _load_pair,
    _lookup,
    _ProofRow,
    _publish_observation,
    _required,
)
from .restore_materialized_control import (
    MaterializedProof,
    materialized_proof,
    retained_snapshot,
)
from .restore_materialized_native import MaterializationProblem, NativeMaterialization
from .restore_operation_progress import (
    MAX_SERIAL,
    OperationAction,
    OperationPhase,
    OperationProgress,
    PauseReason,
)
from .restore_operation_store import RestoreOperation, _append, _at_serial
from .restore_prepared_store import _check_reserved, _expected_serial
from .restore_staged_plan import (
    _MAX_CONTROL,
    _observation_prefix,
    decode_observation,
    limit_fields,
)


@dataclass(frozen=True)
class MaterializationResult:
    operation: RestoreOperation
    proof: MaterializedProof | None


@dataclass(frozen=True)
class _MaterializedRow:
    serial: int
    plan: bytes
    state: bytes
    retained: bytes
    observation: bytes
    digest: bytes
    wire: bytes
    first_serial: int
    last_serial: int


class _MaterializedReaderMetadata(_ApplyingReaderMetadata):
    profile = restore_materialized_schema.PROFILE
    _marker_prefix = restore_materialized_schema.MARKER
    _expected_schema = staticmethod(restore_materialized_schema.expected_schema)


class _MaterializedWriterMetadata(_ApplyingWriterMetadata):
    profile = restore_materialized_schema.PROFILE
    _marker_prefix = restore_materialized_schema.MARKER
    _expected_schema = staticmethod(restore_materialized_schema.expected_schema)
    _install_schema = staticmethod(restore_materialized_schema.install)


def _read_materialized(
    db: sqlite3.Connection, context: _Application
) -> _MaterializedRow | None:
    op = context.operation
    raw = db.execute(
        """SELECT serial,plan,state,retained,observation,digest,wire,first_serial,last_serial
           FROM restore_materialized WHERE operation=?""",
        (op.identity.raw,),
    ).fetchone()
    materialized_actions = (
        OperationAction.MATERIALIZE,
        OperationAction.COMMIT,
        OperationAction.COMMIT_PAUSE,
        OperationAction.COMMIT_RESUME,
        OperationAction.COMPLETE,
        OperationAction.COMPLETE_PAUSE,
        OperationAction.COMPLETE_RESUME,
    )
    if raw is None:
        if op.progress.action in materialized_actions:
            raise StoreError("InvalidStore", "Materialized operation lacks its proof")
        return None
    row = _MaterializedRow(*raw)
    if (
        op.progress.action not in materialized_actions
        or not 0 < row.serial <= op.progress.serial
        or _at_serial(db, op, row.serial).progress.action
        is not OperationAction.MATERIALIZE
        or row.plan != context.prepared.staged.identity.raw
        or row.state != context.inputs.checkpoint.target.raw
    ):
        raise StoreError(
            "InvalidStore", "Materialized proof differs from its event or target"
        )
    return row


def _coverage(
    db: sqlite3.Connection,
    context: _Application,
    *,
    materialized: bool = False,
) -> tuple[_ProofRow, ...]:
    if context.started is None or context.acknowledged != context.total:
        raise StoreError(
            "Stale", "Materialized requires every action to be acknowledged"
        )
    rows = tuple(
        _ProofRow(*row)
        for row in db.execute(
            """SELECT p.ordinal,p.serial,p.digest,p.state,p.observation,p.wire
               FROM restore_applied_pair p JOIN restore_operation_event e USING(operation,serial)
               WHERE p.operation=? AND e.action='apply-ack' AND e.phase='applying'
               ORDER BY p.ordinal""",
            (context.operation.identity.raw,),
        )
    )
    if len(rows) != context.total:
        raise StoreError("InvalidStore", "acknowledged action lacks its Applying proof")
    last = context.started.progress.serial
    for ordinal, row in enumerate(rows):
        if (
            row.ordinal != ordinal
            or not last < row.serial <= context.operation.progress.serial
        ):
            raise StoreError(
                "InvalidStore", "invalid Materialized ordinal or serial coverage"
            )
        last = row.serial
    if materialized:
        links = db.execute(
            "SELECT ordinal,digest FROM restore_materialized_pair WHERE operation=? ORDER BY ordinal",
            (context.operation.identity.raw,),
        ).fetchall()
        if links != [(row.ordinal, row.digest) for row in rows]:
            raise StoreError(
                "InvalidStore", "Materialized proof lacks its exact pair references"
            )
    return rows


def _interval(pairs: tuple[_ProofRow, ...], serial: int) -> tuple[int, int]:
    return (pairs[0].serial, pairs[-1].serial) if pairs else (serial, serial)


def _actions(context: _Application) -> tuple[RestoreAction, ...]:
    return tuple(context.action(ordinal) for ordinal in range(context.total))


def _load_materialized(
    metadata: _AttachmentMetadata,
    context: _Application,
    row: _MaterializedRow,
    pairs: tuple[_ProofRow, ...],
) -> MaterializationResult:
    try:
        state = SnapshotId(row.state)
        retained, _ = retained_snapshot(_actions(context))
        if retained.raw != row.retained:
            raise ValueError("retained State differs from the exact action inventory")
        if (row.first_serial, row.last_serial) != _interval(pairs, row.serial - 1):
            raise ValueError(
                "pair serial interval differs from the acknowledged coverage"
            )
        observation = (
            content.Verifier(metadata._files.read)
            .content(
                ContentId(row.observation),
                max_bytes=_MAX_CONTROL,
            )
            .data
        )
        if observation is None:
            raise ValueError("observation exceeds the control bound")
        fields = decode_observation(
            observation, compact=context.inputs.compact_observation
        )
        if fields[:6] != _observation_prefix(context.inputs, state) or fields[9:11] != [
            0,
            limit_fields(context.inputs.limits),
        ]:
            raise ValueError("observation scope differs from the exact target")
        proof = materialized_proof(
            context.operation.identity,
            context.prepared.staged.identity,
            state,
            retained,
            row.first_serial,
            row.last_serial,
            observation,
            tuple(pair.digest for pair in pairs),
        )
        if proof.wire != row.wire or proof.digest != row.digest:
            raise ValueError("Materialized wire differs from its immutable projection")
    except (TypeError, ValueError) as error:
        raise StoreError(
            "InvalidStore", f"invalid Materialized proof: {error}"
        ) from error
    operation = replace(
        context.operation,
        progress=OperationProgress(
            row.serial, OperationAction.MATERIALIZE, OperationPhase.MATERIALIZED
        ),
    )
    return MaterializationResult(operation, proof)


def _event(
    context: _Application,
    action: OperationAction,
    phase: OperationPhase,
    reason: PauseReason | None = None,
) -> RestoreOperation:
    serial = context.operation.progress.serial
    if serial == MAX_SERIAL:
        raise StoreError("Exhausted", "restore operation event serial exhausted")
    return replace(
        context.operation, progress=OperationProgress(serial + 1, action, phase, reason)
    )


def _reason(error: StoreError | ContentError | OSError) -> PauseReason:
    if isinstance(error, (ApplySyncError, OSError)):
        return PauseReason.DURABILITY_UNVERIFIED
    if isinstance(error, MaterializationProblem):
        return (
            PauseReason.RETENTION_UNVERIFIED
            if error.side == "retention"
            else PauseReason.TARGET_UNVERIFIED
        )
    if isinstance(error, StoreError):
        if error.code in ("InvalidStore", "IdentityMismatch", "UncertainCommit"):
            raise error
        if error.code == "Stale":
            return PauseReason.SPACE_CHANGED
    return PauseReason.EVIDENCE_UNAVAILABLE


def _verify_closures(
    metadata: _AttachmentMetadata,
    context: _Application,
    pairs: tuple[_ProofRow, ...],
) -> None:
    checkpoint = context.inputs.checkpoint
    roots = {checkpoint.working, checkpoint.target, checkpoint.baseline}
    for pair in pairs:
        roots.add(_load_pair(metadata, context, pair).state)
    for root in roots:
        metadata._verify(root)


def _native(
    metadata: _AttachmentMetadata, context: _Application
) -> NativeMaterialization:
    try:
        return NativeMaterialization(
            metadata,
            context.inputs,
            context.prepared.staged,
            physical=_confirmed_projection(metadata, context),
        )
    except StoreError as error:
        if error.code != "RecoveryRequired":
            raise
        raise MaterializationProblem("target", str(error)) from error


class RestoreMaterializedReader(RestoreApplyingReader):
    """Read historical proof or independently recheck the recorded physical result."""

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _MaterializedReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_materialized(
        self, space: WorkspaceId, key: bytes
    ) -> MaterializationResult | None:
        return self._materialized(space, key, verify=False)

    def verify_materialized(
        self, space: WorkspaceId, key: bytes
    ) -> MaterializationResult | None:
        """Recheck current placement and bytes without changing the historical receipt."""
        return self._materialized(space, key, verify=True)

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
                active = _lookup(metadata, db, space, key)
                if active is None:
                    return None
                row = _read_materialized(db, active)
                if row is None:
                    return None
                pairs = _coverage(db, active, materialized=True)
            result = _load_materialized(metadata, active, row, pairs)
            if verify:
                if active.operation.progress.action not in (
                    OperationAction.COMMIT,
                    OperationAction.COMPLETE,
                    OperationAction.COMPLETE_PAUSE,
                    OperationAction.COMPLETE_RESUME,
                ):
                    _check_reserved(active.state, active.inputs, active.prepared)
                _verify_closures(metadata, active, pairs)
                metadata._verify(SnapshotId(row.retained))
                _native(metadata, active).verify(
                    SnapshotId(row.state), _actions(active), sync=False
                )
            return result


class RestoreMaterializedStore(RestoreApplyingStore):
    """Record Materialized after positive whole-result and retention verification."""

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _MaterializedWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_MaterializedWriterMetadata.open(path, repository, timeout=timeout))

    def materialize_restore(
        self,
        space: WorkspaceId,
        *,
        key: bytes,
        expected_serial: int,
    ) -> MaterializationResult:
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                active = _required(metadata, db, space, key)
                current = active.operation
                row = _read_materialized(db, active)
                replay = (
                    _at_serial(db, current, expected_serial + 1)
                    if expected_serial < current.progress.serial
                    else None
                )
                pairs: tuple[_ProofRow, ...]
                if (
                    replay is not None
                    and replay.progress.action is OperationAction.MATERIALIZE_PAUSE
                ):
                    pairs = ()
                elif (
                    row is not None
                    and replay is not None
                    and replay.progress.serial == row.serial
                ):
                    pairs = _coverage(db, active, materialized=True)
                elif (
                    current.progress.serial == expected_serial
                    and current.progress.phase is OperationPhase.APPLYING
                ):
                    pairs = _coverage(db, active)
                else:
                    raise StoreError(
                        "Stale", "Materialized needs the exact Applying serial"
                    )
            if replay is not None:
                self._seal_replay()
                if row is not None and replay.progress.serial == row.serial:
                    return _load_materialized(metadata, active, row, pairs)
                return MaterializationResult(replay, None)

            outcome = _event(
                active, OperationAction.MATERIALIZE, OperationPhase.MATERIALIZED
            )
            proof = None
            try:
                _check_reserved(active.state, active.inputs, active.prepared)
                _verify_closures(metadata, active, pairs)
                actions = _actions(active)
                target = active.inputs.checkpoint.target
                retained, objects = retained_snapshot(actions)
                metadata._publish(retained, objects.get)
                observation = _native(metadata, active).verify(
                    target, actions, sync=True
                )
                observation_id = _publish_observation(metadata, observation)
                first, last = _interval(pairs, expected_serial)
                proof = materialized_proof(
                    current.identity,
                    active.prepared.staged.identity,
                    target,
                    retained,
                    first,
                    last,
                    observation,
                    tuple(pair.digest for pair in pairs),
                )
            except (StoreError, ContentError, OSError) as error:
                outcome = _event(
                    active,
                    OperationAction.MATERIALIZE_PAUSE,
                    OperationPhase.PAUSED,
                    _reason(error),
                )
            with metadata._transaction("restore-materialized") as db:
                _equal(metadata, db, space, key, active)
                if proof is not None:
                    db.execute(
                        """INSERT INTO restore_materialized_pair(operation,ordinal,digest)
                           SELECT operation,ordinal,digest FROM restore_applied_pair WHERE operation=?""",
                        (current.identity.raw,),
                    )
                    db.execute(
                        "INSERT INTO restore_materialized VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (
                            current.identity.raw,
                            outcome.progress.serial,
                            active.prepared.staged.identity.raw,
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

    def resume_materialization(
        self,
        space: WorkspaceId,
        *,
        key: bytes,
        expected_serial: int,
    ) -> RestoreOperation:
        """Requalify a complete but paused Applying result without moving files."""
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                active = _required(metadata, db, space, key)
                current = active.operation
                replay = (
                    _at_serial(db, current, expected_serial + 1)
                    if expected_serial < current.progress.serial
                    else None
                )
                pairs = _coverage(db, active) if replay is None else ()
            if replay is not None:
                if replay.progress.action is not OperationAction.MATERIALIZE_RESUME:
                    raise StoreError(
                        "Stale", "original serial has a different transition"
                    )
                self._seal_replay()
                return replay
            if (
                current.progress.serial != expected_serial
                or current.progress.action is not OperationAction.MATERIALIZE_PAUSE
            ):
                raise StoreError(
                    "Stale", "resume needs the current Materialized verification pause"
                )
            outcome = _event(
                active, OperationAction.MATERIALIZE_RESUME, OperationPhase.APPLYING
            )
            _check_reserved(active.state, active.inputs, active.prepared)
            _verify_closures(metadata, active, pairs)
            _native(metadata, active).verify(
                active.inputs.checkpoint.target, _actions(active), sync=False
            )
            with metadata._transaction("restore-materialized") as db:
                _equal(metadata, db, space, key, active)
                _append(db, outcome)
            return outcome
