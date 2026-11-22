"""Run and acknowledge the first confirmed Safety action under its original owner."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import restore_safety_action_schema
from .attachment_reader import _AttachmentMetadata
from .errors import ContentError
from .identities import RepositoryId, WorkspaceId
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
    _required,
)
from .restore_materialized_store import _event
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
    _prior_evidence,
    _read_evidence,
    _verify_recovery_pins,
)
from .restore_safety_action_native import NativeSafetyAction
from .restore_safety_native import safety_stage_digest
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
    db: sqlite3.Connection, context: _Application
) -> tuple[int, int, bytes, bytes] | None:
    row: tuple[int, int, bytes, bytes] | None = db.execute(
        "SELECT generation,ready_serial,intent,action FROM restore_safety_attempt WHERE operation=?",
        (context.operation.identity.raw,),
    ).fetchone()
    return row


def _action(ready: SafetyReady) -> RestoreAction:
    plan = ready.plan
    if not plan.intent.actions:
        raise StoreError("InvalidStore", "Safety move authority needs a first action")
    return decode_action_wire(
        plan.intent.actions[0],
        plan.intent.operation,
        plan.intent.generation,
        0,
        plan.stage,
    )


@dataclass(frozen=True)
class _Move:
    ready: SafetyReady
    action: RestoreAction
    pairs: tuple[_ProofRow, ...]
    earlier: tuple[bytes, ...]
    attempted: bool

    def authority(self) -> tuple[int, int, bytes, bytes]:
        plan = self.ready.plan.intent
        return (
            plan.generation,
            self.ready.operation.progress.serial,
            plan.identity.raw,
            plan.actions[0],
        )


def _move(db: sqlite3.Connection, context: _Application) -> _Move | None:
    attempt = _attempt(db, context)
    ready_serial = context.operation.progress.serial if attempt is None else attempt[1]
    ready = _read_ready(db, context, ready_serial - 1)
    if ready is None:
        raise StoreError(
            "InvalidStore", "Safety move needs a durable stage publication"
        )
    if attempt is None and not ready.plan.intent.actions:
        return None
    action = _action(ready)
    pairs, earlier = _prior_evidence(db, context, ready.plan.intent.generation)
    result = _Move(ready, action, pairs, earlier, attempt is not None)
    if attempt is not None and attempt != result.authority():
        raise StoreError(
            "InvalidStore", "Safety move authority differs from the first action"
        )
    return result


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
    verify_recovery_retention(metadata, context, plan.draft.stage_state, retained)
    return NativeSafetyAction(metadata, context.inputs, plan, live, stage)


def _pair(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    context: _Application,
    generation: int,
) -> AppliedPair | None:
    row = db.execute(
        """SELECT ordinal,serial,digest,state,observation,wire FROM restore_safety_pair
           WHERE operation=? AND generation=?""",
        (context.operation.identity.raw, generation),
    ).fetchone()
    if row is None:
        return None
    move = _move(db, context)
    if (
        move is None
        or not move.attempted
        or move.ready.plan.intent.generation != generation
        or _at_serial(db, context.operation, row[1]).progress.action is not _ACK
    ):
        raise StoreError(
            "InvalidStore", "Safety post-pair lacks its acknowledgment and authority"
        )
    return _load_pair(
        metadata, context, _ProofRow(*row), action=move.action, generation=generation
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
        self, space: WorkspaceId, key: bytes, generation: int
    ) -> AppliedPair | None:
        _workspace_id(space)
        _key(key)
        _expected_serial(generation)
        if generation == 0:
            raise ValueError("Safety recovery starts at generation 1")
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            context = _lookup(metadata, db, space, key)
            return None if context is None else _pair(metadata, db, context, generation)


class RestoreSafetyActionStore(RestoreSafetyReadyStore):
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
        if _attempt(db, context) is not None:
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
                in _STARTS
            )
        if safety:
            return self.apply_first_safety_action(
                space, key=key, expected_serial=expected_serial
            )
        return super().apply_next(space, key=key, expected_serial=expected_serial)

    def apply_first_safety_action(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> ApplyResult:
        """Verify and move ordinal zero, or acknowledge its verified post-pair."""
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
                    not in _STARTS
                ):
                    raise StoreError(
                        "Stale",
                        "Safety move needs the exact publication or resume serial",
                    )
                if expected_serial < current.progress.serial:
                    replay = _at_serial(db, current, expected_serial + 1)
                    if replay.progress.action not in (_ACK, _PAUSE):
                        raise StoreError(
                            "Stale", "original serial has a different transition"
                        )
                    proof = None
                    if replay.progress.action is _ACK:
                        authority = _attempt(db, context)
                        if (
                            authority is None
                            or (proof := _pair(metadata, db, context, authority[0]))
                            is None
                        ):
                            raise StoreError(
                                "InvalidStore", "Safety acknowledgment lacks its pair"
                            )
                    move = None
                else:
                    replay = None
                    move = _move(db, context)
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
                    db.execute(
                        "INSERT INTO restore_safety_attempt VALUES(?,?,?,?,?)",
                        (current.identity.raw, *move.authority()),
                    )
            proof = None
            observation = None
            try:
                native = _native(metadata, context, move)
                proof = native.advance(move.action, outcome.progress.serial)
                draft = move.ready.plan.draft
                verify_recovery_retention(
                    metadata,
                    context,
                    draft.stage_state,
                    _read_evidence(metadata, draft.stage_evidence),
                )
                observation = _publish_observation(metadata, proof.observation)
            except (StoreError, ContentError, OSError) as error:
                outcome = _event(
                    context, _PAUSE, OperationPhase.PAUSED, _blocker(error)
                )
            with metadata._transaction("restore-safety-action") as db:
                _equal(metadata, db, space, key, context)
                if proof is not None and observation is not None:
                    db.execute(
                        "INSERT INTO restore_safety_pair VALUES(?,?,?,?,?,?,?,?)",
                        (
                            current.identity.raw,
                            move.ready.plan.intent.generation,
                            proof.ordinal,
                            proof.serial,
                            proof.digest,
                            proof.state.raw,
                            observation.raw,
                            proof.wire,
                        ),
                    )
                _append(db, outcome)
            return ApplyResult(outcome, None if observation is None else proof)

    def resume_safety_action(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        """Recheck a paused first action before continuing the same generation."""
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
                move = _move(db, context)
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
