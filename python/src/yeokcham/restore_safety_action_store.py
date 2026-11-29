"""Run and acknowledge the first confirmed Safety action under its original owner."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import restore_safety_action_schema
from .attachment_reader import _AttachmentMetadata
from .errors import ContentError
from .identities import ContentId, RepositoryId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_apply_control import (
    AppliedPair,
    PairClass,
    RestoreAction,
    decode_action_wire,
)
from .restore_applying_store import (
    ApplyResult,
    _Application,
    _blocker,
    _equal,
    _load_pair,
    _lookup,
    _ProofRow,
    _publish_observation,
    _read_evidence,
    _required,
)
from .restore_materialized_store import _event
from .restore_numbered_retention import verify_numbered_stages
from .restore_operation_progress import OperationAction, OperationPhase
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
from .restore_safety_action_native import NativeSafetyAction, safety_pair_stage_digest
from .restore_safety_native import safety_binding, safety_stage_digest
from .restore_safety_ready_store import (
    RestoreSafetyReadyReader,
    RestoreSafetyReadyStore,
    SafetyReady,
    _read_ready,
    _SafetyReadyReaderMetadata,
    _SafetyReadyWriterMetadata,
)

_READY = OperationAction.RECOVERY_SAFETY_READY
_ACK = OperationAction.RECOVERY_SAFETY_ACK
_PAUSE = OperationAction.RECOVERY_SAFETY_PAUSE
_RESUME = OperationAction.RECOVERY_SAFETY_RESUME
_STARTS = (_READY, _RESUME)


class _SafetyActionReaderMetadata(_SafetyReadyReaderMetadata):
    profile = restore_safety_action_schema.PROFILE
    _marker_prefix = restore_safety_action_schema.MARKER
    _expected_schema = staticmethod(restore_safety_action_schema.expected_schema)


class _SafetyActionWriterMetadata(_SafetyReadyWriterMetadata):
    profile = restore_safety_action_schema.PROFILE
    _marker_prefix = restore_safety_action_schema.MARKER
    _expected_schema = staticmethod(restore_safety_action_schema.expected_schema)
    _install_schema = staticmethod(restore_safety_action_schema.install)


def _attempt(
    db: sqlite3.Connection, context: _Application, generation: int
) -> tuple[int, int, bytes, bytes] | None:
    row: tuple[int, int, bytes, bytes] | None = db.execute(
        """SELECT generation,ready_serial,intent,action FROM restore_safety_attempt
           WHERE operation=? AND generation=?""",
        (context.operation.identity.raw, generation),
    ).fetchone()
    return row


def _action(ready: SafetyReady, ordinal: int) -> RestoreAction:
    plan = ready.plan
    if not 0 <= ordinal < len(plan.intent.actions):
        raise StoreError("InvalidStore", "Safety move lacks its confirmed action")
    return decode_action_wire(
        plan.intent.actions[ordinal],
        plan.intent.operation,
        plan.intent.generation,
        ordinal,
        plan.stage,
    )


def _ready_for_move(
    db: sqlite3.Connection,
    context: _Application,
    attempt: tuple[int, int, bytes, bytes] | None,
) -> SafetyReady:
    ready_serial = context.operation.progress.serial if attempt is None else attempt[1]
    ready = _read_ready(db, context, ready_serial - 1)
    if ready is None:
        raise StoreError(
            "InvalidStore", "Safety move needs a durable stage publication"
        )
    if attempt is not None and (
        not ready.plan.intent.actions or attempt != _authority(ready)
    ):
        raise StoreError(
            "InvalidStore", "Safety move authority differs from its confirmed plan"
        )
    return ready


def _authority(ready: SafetyReady) -> tuple[int, int, bytes, bytes]:
    plan = ready.plan.intent
    return (
        plan.generation,
        ready.operation.progress.serial,
        plan.identity.raw,
        plan.actions[0],
    )


@dataclass(frozen=True)
class _Checkpoint:
    pair: _ProofRow
    stage: ContentId
    stage_digest: bytes


@dataclass(frozen=True)
class _Move:
    ready: SafetyReady
    action: RestoreAction
    pairs: tuple[_ProofRow, ...]
    earlier: tuple[bytes, ...]
    attempted: bool
    previous: _Checkpoint | None


def _move(
    db: sqlite3.Connection, context: _Application, *, ordered: bool
) -> _Move | None:
    generation = _latest_generation(db, context)
    attempt = _attempt(db, context, generation)
    ready = _ready_for_move(db, context, attempt)
    total = len(ready.plan.intent.actions)
    current = context.operation
    operation = current.identity.raw
    ordinal = 0
    previous = None
    if ordered and attempt is not None:
        count = db.execute(
            "SELECT action_count FROM restore_safety_attempt WHERE operation=? AND generation=?",
            (operation, generation),
        ).fetchone()
        ordinal, last, serial = db.execute(
            "SELECT count(*),max(ordinal),max(serial) FROM restore_safety_pair WHERE operation=? AND generation=?",
            (operation, generation),
        ).fetchone()
        if (
            count != (total,)
            or not 0 <= ordinal <= total
            or last != (ordinal - 1 if ordinal else None)
            or (current.progress.action is _ACK and serial != current.progress.serial)
            or (
                serial is not None
                and not ready.operation.progress.serial
                < serial
                <= current.progress.serial
            )
        ):
            raise StoreError(
                "InvalidStore", "Safety acknowledgments are not an exact ordered prefix"
            )
        if ordinal and ordinal < total:
            row = db.execute(
                """SELECT ordinal,serial,digest,state,observation,wire,stage_observation,stage_digest
                   FROM restore_safety_pair WHERE operation=? AND generation=? AND ordinal=?""",
                (operation, generation, ordinal - 1),
            ).fetchone()
            if (
                row is None
                or row[1] != serial
                or _at_serial(db, current, serial).progress.action is not _ACK
            ):
                raise StoreError(
                    "InvalidStore", "Safety checkpoint lacks its acknowledgment"
                )
            previous = _Checkpoint(_ProofRow(*row[:6]), ContentId(row[6]), row[7])
    if ordinal == total:
        return None
    if current.progress.action is _ACK and previous is None:
        raise StoreError(
            "InvalidStore", "Safety progress lacks its acknowledged prefix"
        )
    pairs, earlier = _prior_evidence(db, context, generation)
    return _Move(
        ready, _action(ready, ordinal), pairs, earlier, attempt is not None, previous
    )


def _native(
    metadata: _AttachmentMetadata, context: _Application, move: _Move
) -> NativeSafetyAction:
    context.check_recovery_space()
    plan = move.ready.plan
    live, retained = _verify_recovery_pins(
        metadata,
        context,
        plan.draft,
        plan.intent.generation,
        move.pairs,
        (*move.earlier, plan.staged_digest),
    )
    stage = _read_evidence(metadata, plan.staged_evidence)
    if safety_stage_digest(stage) != plan.staged_digest:
        raise StoreError(
            "InvalidStore", "Safety stage proof differs from its pinned digest"
        )
    metadata._verify(plan.staged_state)
    verify_recovery_retention(
        metadata,
        context,
        plan.draft.stage_state,
        retained,
        allow_rebind=plan.intent.generation == 1,
    )
    verify_numbered_stages(metadata, context, plan.draft.retained_stages, sync=True)
    previous = None
    if (checkpoint := move.previous) is not None:
        proof = _load_pair(
            metadata,
            context,
            checkpoint.pair,
            action=_action(move.ready, checkpoint.pair.ordinal),
            generation=plan.intent.generation,
        )
        metadata._verify(proof.state)
        stage_post = _read_evidence(metadata, checkpoint.stage)
        if safety_pair_stage_digest(stage_post) != checkpoint.stage_digest:
            raise StoreError(
                "InvalidStore", "Safety checkpoint stage differs from its digest"
            )
        previous = (proof, stage_post)

    def check_retained() -> None:
        verify_numbered_stages(metadata, context, plan.draft.retained_stages)

    return NativeSafetyAction(
        metadata,
        context.inputs,
        plan,
        live,
        stage,
        previous=previous,
        check_retained=check_retained if plan.draft.retained_stages else None,
        physical=safety_binding(metadata, context, plan.intent.generation, plan.stage),
    )


def _pair(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    context: _Application,
    generation: int,
    ordinal: int,
) -> AppliedPair | None:
    row = db.execute(
        """SELECT ordinal,serial,digest,state,observation,wire FROM restore_safety_pair
           WHERE operation=? AND generation=? AND ordinal=?""",
        (context.operation.identity.raw, generation, ordinal),
    ).fetchone()
    if row is None:
        return None
    attempt = _attempt(db, context, generation)
    if (
        attempt is None
        or _at_serial(db, context.operation, row[1]).progress.action is not _ACK
    ):
        raise StoreError(
            "InvalidStore", "Safety post-pair lacks its acknowledgment and authority"
        )
    ready = _ready_for_move(db, context, attempt)
    return _load_pair(
        metadata,
        context,
        _ProofRow(*row),
        action=_action(ready, ordinal),
        generation=generation,
    )


class RestoreSafetyActionReader(RestoreSafetyReadyReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _SafetyActionReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_safety_pair(
        self, space: WorkspaceId, key: bytes, generation: int, ordinal: int = 0
    ) -> AppliedPair | None:
        _workspace_id(space)
        _key(key)
        _expected_serial(generation)
        if generation == 0:
            raise ValueError("Safety recovery starts at generation 1")
        if type(ordinal) is not int or not 0 <= ordinal < 8192:
            raise ValueError("invalid Safety action ordinal")
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            context = _lookup(metadata, db, space, key)
            return (
                None
                if context is None
                else _pair(metadata, db, context, generation, ordinal)
            )


class RestoreSafetyActionStore(RestoreSafetyReadyStore):
    _ordered_safety_actions = False
    _safety_starts: tuple[OperationAction, ...] = _STARTS

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _SafetyActionWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_SafetyActionWriterMetadata.open(path, repository, timeout=timeout))

    def _check_recovery_pause(
        self, db: sqlite3.Connection, context: _Application
    ) -> None:
        if (
            not context.numbered_recovery
            and _attempt(db, context, _latest_generation(db, context)) is not None
        ):
            raise StoreError(
                "RecoveryRequired",
                "keep the Safety generation that owns its displaced files",
            )

    def apply_next(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> ApplyResult:
        _workspace_id(space)
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            operation = _lookup_operation(metadata, db, space, key)
            safety = (
                operation is not None
                and expected_serial <= operation.progress.serial
                and _at_serial(db, operation, expected_serial).progress.action
                in self._safety_starts
            )
        if safety:
            return self._apply_safety_action(
                space, key=key, expected_serial=expected_serial
            )
        return super().apply_next(space, key=key, expected_serial=expected_serial)

    def apply_first_safety_action(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> ApplyResult:
        """Verify and move ordinal zero, or acknowledge its verified post-pair."""
        return self._apply_safety_action(
            space, key=key, expected_serial=expected_serial, first_only=True
        )

    def _apply_safety_action(
        self,
        space: WorkspaceId,
        *,
        key: bytes,
        expected_serial: int,
        first_only: bool = False,
    ) -> ApplyResult:
        _workspace_id(space)
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                current = context.operation
                if expected_serial > current.progress.serial or _at_serial(
                    db, current, expected_serial
                ).progress.action not in (
                    _STARTS if first_only else self._safety_starts
                ):
                    raise StoreError(
                        "Stale",
                        "Safety move needs the exact publication, acknowledgment or resume serial",
                    )
                if (
                    first_only
                    and db.execute(
                        """SELECT 1 FROM restore_safety_pair p JOIN restore_recovery_generation g
                           USING(operation,generation) WHERE p.operation=? AND p.serial<=?
                           AND g.generation=(SELECT max(generation) FROM restore_recovery_generation
                                             WHERE operation=p.operation AND serial<=?) LIMIT 1""",
                        (current.identity.raw, expected_serial, expected_serial),
                    ).fetchone()
                ):
                    raise StoreError(
                        "Stale", "first Safety action has already been acknowledged"
                    )
                if expected_serial < current.progress.serial:
                    replay = _at_serial(db, current, expected_serial + 1)
                    if replay.progress.action not in (_ACK, _PAUSE):
                        raise StoreError(
                            "Stale", "original serial has a different transition"
                        )
                    proof = None
                    if replay.progress.action is _ACK:
                        scope = db.execute(
                            "SELECT generation,ordinal FROM restore_safety_pair WHERE operation=? AND serial=?",
                            (current.identity.raw, replay.progress.serial),
                        ).fetchone()
                        if (
                            scope is None
                            or (proof := _pair(metadata, db, context, *scope)) is None
                        ):
                            raise StoreError(
                                "InvalidStore", "Safety acknowledgment lacks its pair"
                            )
                    move = None
                else:
                    replay = None
                    move = _move(db, context, ordered=self._ordered_safety_actions)
            if replay is not None:
                self._seal_replay()
                return ApplyResult(replay, proof)
            if move is None:
                return ApplyResult(current, None)

            outcome = _event(context, _ACK, OperationPhase.RECOVERY)
            if not move.attempted:
                native = _native(metadata, context, move)
                if native.classify(move.action) is not PairClass.PRE:
                    raise StoreError(
                        "RecoveryRequired", "Safety move needs an exact first pre-pair"
                    )
                with metadata._transaction("restore-safety-attempt") as db:
                    _equal(metadata, db, space, key, context)
                    args = (current.identity.raw, *_authority(move.ready))
                    if self._ordered_safety_actions:
                        db.execute(
                            "INSERT INTO restore_safety_attempt VALUES(?,?,?,?,?,?)",
                            (*args, len(move.ready.plan.intent.actions)),
                        )
                    else:
                        db.execute(
                            "INSERT INTO restore_safety_attempt VALUES(?,?,?,?,?)", args
                        )
            proof = None
            observation = None
            retained_evidence = None
            try:
                native = _native(metadata, context, move)
                if self._ordered_safety_actions:
                    proof, checkpoint = native.advance_with_stage(
                        move.action, outcome.progress.serial
                    )
                    retained_evidence = (
                        _publish_observation(metadata, checkpoint).raw,
                        safety_pair_stage_digest(checkpoint),
                    )
                else:
                    proof = native.advance(move.action, outcome.progress.serial)
                draft = move.ready.plan.draft
                verify_recovery_retention(
                    metadata,
                    context,
                    draft.stage_state,
                    _read_evidence(metadata, draft.stage_evidence),
                    allow_rebind=draft.intent.generation == 1,
                )
                verify_numbered_stages(metadata, context, draft.retained_stages)
                observation = _publish_observation(metadata, proof.observation)
            except (StoreError, ContentError, OSError) as error:
                outcome = _event(
                    context, _PAUSE, OperationPhase.PAUSED, _blocker(error)
                )
            with metadata._transaction("restore-safety-action") as db:
                _equal(metadata, db, space, key, context)
                if proof is not None and observation is not None:
                    columns = (
                        current.identity.raw,
                        move.ready.plan.intent.generation,
                        proof.ordinal,
                        proof.serial,
                        proof.digest,
                        proof.state.raw,
                        observation.raw,
                        proof.wire,
                    )
                    if retained_evidence is None:
                        db.execute(
                            "INSERT INTO restore_safety_pair VALUES(?,?,?,?,?,?,?,?)",
                            columns,
                        )
                    else:
                        db.execute(
                            "INSERT INTO restore_safety_pair VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (*columns, *retained_evidence),
                        )
                _append(db, outcome)
            return ApplyResult(outcome, None if observation is None else proof)

    def resume_safety_action(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        """Recheck a paused action before continuing the same generation."""
        _workspace_id(space)
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                current = context.operation
                if (
                    expected_serial > current.progress.serial
                    or _at_serial(db, current, expected_serial).progress.action
                    is not _PAUSE
                ):
                    raise StoreError(
                        "Stale", "Safety move resume needs its exact pause serial"
                    )
                replay = (
                    _at_serial(db, current, expected_serial + 1)
                    if expected_serial < current.progress.serial
                    else None
                )
                move = (
                    None
                    if replay is not None
                    else _move(db, context, ordered=self._ordered_safety_actions)
                )
            if replay is not None:
                if replay.progress.action is not _RESUME:
                    raise StoreError(
                        "Stale", "original pause has a different transition"
                    )
                self._seal_replay()
                return replay
            if move is None or not move.attempted:
                raise StoreError(
                    "InvalidStore", "Safety move pause lacks its authority"
                )
            native = _native(metadata, context, move)
            if native.classify(move.action) is PairClass.UNVERIFIED:
                raise StoreError(
                    "RecoveryRequired", "Safety move still lacks an exact pair"
                )
            outcome = _event(context, _RESUME, OperationPhase.RECOVERY)
            with metadata._transaction("restore-safety-action") as db:
                _equal(metadata, db, space, key, context)
                _append(db, outcome)
            return outcome
