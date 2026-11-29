"""Authorize, acknowledge and recover generation-zero Applying under one key."""

import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self

from . import _attachment_linux as linux
from . import content, restore_applying_schema
from .attachment_control import NativeKey
from .attachment_reader import _AttachmentMetadata
from .detached_store import SpaceState
from .errors import Code, ContentError
from .identities import ContentId, RepositoryId, SnapshotId, StoredObjectId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_apply_control import (
    AppliedPair,
    PairClass,
    RestoreAction,
    RestoreConfirmation,
    decode_action,
    post_pair,
)
from .restore_apply_native import ApplySyncError, NativeApplication
from .restore_materialized_native import NativeMaterialization
from .restore_operation_progress import (
    _RECOVERY_ACTIONS,
    MAX_SERIAL,
    OperationAction,
    OperationPhase,
    OperationProgress,
    PauseReason,
)
from .restore_operation_store import (
    RestoreOperation,
    RestoreRecoveryInspection,
    _append,
    _at_serial,
    _lookup_operation,
)
from .restore_prepared_store import (
    PreparedRestore,
    RestorePreparedReader,
    RestorePreparedStore,
    _check_reserved,
    _expected_serial,
    _lookup_prepared,
    _lookup_stage,
    _prepared_next,
    _PreparedReaderMetadata,
    _PreparedWriterMetadata,
    _verify,
)
from .restore_staged_plan import (
    _MAX_CONTROL,
    StageInputs,
    _observation_prefix,
    decode_observation,
    limit_fields,
)


@dataclass(frozen=True)
class ApplyResult:
    operation: RestoreOperation
    pair: AppliedPair | None


@dataclass(frozen=True)
class ApplicationInspection:
    operation: RestoreOperation
    acknowledged: int
    total: int
    classification: PairClass | None
    blocker: PauseReason | None


@dataclass(frozen=True)
class _Application:
    operation: RestoreOperation
    inputs: StageInputs
    state: SpaceState
    prepared: PreparedRestore
    started: RestoreOperation | None
    acknowledged: int
    recovery_reservation: int | None
    numbered_recovery: bool

    @property
    def expected_next(self) -> int | None:
        return _prepared_next(self.inputs, self.prepared, self.recovery_reservation)

    def check_recovery_space(self) -> None:
        intent = self.operation.plan.intent
        if self.state != SpaceState(
            intent.workspace, intent.version, intent.source, self.expected_next
        ):
            raise StoreError("Stale", "Recovery Space preimage changed")

    @property
    def total(self) -> int:
        return len(self.prepared.staged.actions)

    def action(self, ordinal: int) -> RestoreAction:
        return decode_action(self.prepared.staged, self.operation.identity, ordinal)


@dataclass(frozen=True)
class _ProofRow:
    ordinal: int
    serial: int
    digest: bytes
    state: bytes
    observation: bytes
    wire: bytes


class _ApplyingReaderMetadata(_PreparedReaderMetadata):
    profile = restore_applying_schema.PROFILE
    _marker_prefix = restore_applying_schema.MARKER
    _expected_schema = staticmethod(restore_applying_schema.expected_schema)


class _ApplyingWriterMetadata(_PreparedWriterMetadata):
    profile = restore_applying_schema.PROFILE
    _marker_prefix = restore_applying_schema.MARKER
    _expected_schema = staticmethod(restore_applying_schema.expected_schema)
    _install_schema = staticmethod(restore_applying_schema.install)


def _confirmation(prepared: PreparedRestore) -> RestoreConfirmation:
    return RestoreConfirmation(
        prepared.operation.identity,
        prepared.staged.identity,
        prepared.staged.nonce,
    )


def _lookup(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    space: WorkspaceId,
    key: bytes,
) -> _Application | None:
    op = _lookup_operation(metadata, db, space, key)
    if op is None:
        return None
    found = _lookup_stage(metadata, db, op)
    prepared = _lookup_prepared(db, op, None if found is None else found[0])
    if prepared is None:
        return None
    assert found is not None
    _, inputs, state = found
    recovery_reservation = metadata._latest_recovery_reservation(db, op.identity.raw)
    row = db.execute(
        "SELECT serial,confirmation,actions FROM restore_applying WHERE operation=?",
        (op.identity.raw,),
    ).fetchone()
    if row is None:
        if op.progress.phase not in (
            OperationPhase.PREPARED,
            OperationPhase.CANCELLED,
        ) and op.progress.action not in (
            OperationAction.CANCEL_PAUSE,
            *_RECOVERY_ACTIONS,
        ):
            raise StoreError("InvalidStore", "Applying operation lacks confirmation")
        return _Application(
            op,
            inputs,
            state,
            prepared,
            None,
            0,
            recovery_reservation,
            metadata._numbered_recovery,
        )
    serial, wire, actions = row
    if (
        not prepared.operation.progress.serial < serial <= op.progress.serial
        or wire != _confirmation(prepared).encode(metadata.repository, space)
        or actions != len(prepared.staged.actions)
        or not (
            op.progress.phase
            in (
                OperationPhase.APPLYING,
                OperationPhase.MATERIALIZED,
                OperationPhase.COMMITTED,
                OperationPhase.COMPLETED,
            )
            or op.progress.action
            in (
                OperationAction.APPLY_PAUSE,
                OperationAction.MATERIALIZE_PAUSE,
                OperationAction.COMMIT_PAUSE,
                OperationAction.COMPLETE_PAUSE,
                *_RECOVERY_ACTIONS,
            )
        )
    ):
        raise StoreError("InvalidStore", "Applying owner differs from confirmed Plan")
    started = _at_serial(db, op, serial)
    count, last = db.execute(
        "SELECT count(*),max(ordinal) FROM restore_applied_pair WHERE operation=?",
        (op.identity.raw,),
    ).fetchone()
    if (
        started.progress.action is not OperationAction.APPLY
        or _at_serial(db, op, serial - 1).progress.phase is not OperationPhase.PREPARED
        or not 0 <= count <= actions
        or last != (None if count == 0 else count - 1)
        or (
            count != actions
            and op.progress.action
            in (
                OperationAction.MATERIALIZE,
                OperationAction.MATERIALIZE_PAUSE,
                OperationAction.MATERIALIZE_RESUME,
                OperationAction.COMMIT,
                OperationAction.COMMIT_PAUSE,
                OperationAction.COMMIT_RESUME,
                OperationAction.COMPLETE,
                OperationAction.COMPLETE_PAUSE,
                OperationAction.COMPLETE_RESUME,
            )
        )
    ):
        raise StoreError("InvalidStore", "invalid Applying progress or proof sequence")
    return _Application(
        op,
        inputs,
        state,
        prepared,
        started,
        count,
        recovery_reservation,
        metadata._numbered_recovery,
    )


def _required(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    space: WorkspaceId,
    key: bytes,
) -> _Application:
    context = _lookup(metadata, db, space, key)
    if context is None:
        raise StoreError(
            "RecoveryRequired", "restore must be Prepared under the original key"
        )
    return context


def _read_row(
    db: sqlite3.Connection,
    context: _Application,
    ordinal: int,
) -> _ProofRow | None:
    row = db.execute(
        """SELECT ordinal,serial,digest,state,observation,wire FROM restore_applied_pair
           WHERE operation=? AND ordinal=?""",
        (context.operation.identity.raw, ordinal),
    ).fetchone()
    return None if row is None else _ProofRow(*row)


def _load_pair(
    metadata: _AttachmentMetadata,
    context: _Application,
    row: _ProofRow,
    *,
    action: RestoreAction | None = None,
    generation: int = 0,
) -> AppliedPair:
    verified = content.Verifier(metadata._files.read).content(
        ContentId(row.observation),
        max_bytes=_MAX_CONTROL,
    )
    observation = verified.data
    if observation is None:
        raise StoreError("InvalidStore", "post-pair observation exceeds control bound")
    try:
        state = SnapshotId(row.state)
        values = decode_observation(
            observation, compact=context.inputs.compact_observation
        )
        if values[:6] != _observation_prefix(context.inputs, state) or values[9:11] != [
            0,
            limit_fields(context.inputs.limits),
        ]:
            raise ValueError("observation scope differs")
        if action is None:
            action = context.action(row.ordinal)
        if action.ordinal != row.ordinal:
            raise ValueError("post-pair ordinal differs from the action")
        pair = post_pair(
            context.operation.identity,
            action,
            row.serial,
            state,
            observation,
            generation=generation,
        )
        if pair.wire != row.wire or pair.digest != row.digest:
            raise ValueError("post-pair projection differs")
    except (TypeError, ValueError, IndexError, ContentError) as error:
        raise StoreError(
            "InvalidStore", f"invalid restore post-pair: {error}"
        ) from error
    return pair


def _read_evidence(metadata: _AttachmentMetadata, identity: ContentId) -> bytes:
    value = (
        content.Verifier(metadata._files.read)
        .content(identity, max_bytes=_MAX_CONTROL)
        .data
    )
    if value is None:
        raise StoreError("InvalidStore", "Recovery evidence exceeds the control bound")
    return value


def _publish_observation(
    metadata: _AttachmentMetadata, observation: bytes
) -> ContentId:
    def put(identity: StoredObjectId, raw: bytes) -> None:
        metadata._files.put(
            identity, len(raw), (raw[i : i + 65536] for i in range(0, len(raw), 65536))
        )

    identity = content.write_content([observation], put, expected_size=len(observation))
    if (
        content.Verifier(metadata._files.read)
        .content(identity, max_bytes=_MAX_CONTROL)
        .data
        != observation
    ):
        raise ContentError(Code.INTEGRITY, "published observation failed verification")
    return identity


def _native(metadata: _AttachmentMetadata, context: _Application) -> NativeApplication:
    _check_reserved(context.state, context.inputs, context.prepared)
    return NativeApplication(
        metadata,
        context.inputs,
        context.prepared.staged,
        physical=_confirmed_projection(metadata, context),
    )


def _confirmed_projection(
    metadata: _AttachmentMetadata, context: _Application
) -> tuple[StageInputs, NativeKey] | None:
    if (
        context.started is None
        or not context.inputs.compact_observation
        or context.prepared.staged.stage.boot == linux.boot_id()
    ):
        return None
    from .managed_rebind import _stable_restore_projection

    return _stable_restore_projection(metadata, context)


def _blocker(error: StoreError | ContentError | OSError) -> PauseReason:
    if isinstance(error, (ApplySyncError, OSError)):
        return PauseReason.DURABILITY_UNVERIFIED
    if isinstance(error, StoreError) and error.code in (
        "InvalidStore",
        "UncertainCommit",
        "IdentityMismatch",
    ):
        raise error
    return PauseReason.PAIR_UNVERIFIED


def _event(
    context: _Application,
    action: OperationAction,
    *,
    reason: PauseReason | None = None,
) -> RestoreOperation:
    serial = context.operation.progress.serial
    if serial == MAX_SERIAL:
        raise StoreError("Exhausted", "restore operation event serial exhausted")
    return replace(
        context.operation,
        progress=OperationProgress(
            serial + 1,
            action,
            OperationPhase.APPLYING if reason is None else OperationPhase.PAUSED,
            reason,
        ),
    )


def _equal(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    space: WorkspaceId,
    key: bytes,
    expected: _Application,
) -> None:
    if _lookup(metadata, db, space, key) != expected:
        raise StoreError("Stale", "Applying owner changed before COMMIT")


class RestoreApplyingReader(RestorePreparedReader):
    """Find durable receipts and classify the next action without moving files."""

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _ApplyingReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_application(
        self, space: WorkspaceId, key: bytes
    ) -> ApplicationInspection | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader():
            with metadata._connection() as db:
                active = _lookup(metadata, db, space, key)
            if active is None or active.started is None:
                return None
            classification = None
            blocker = active.operation.progress.reason
            if (
                active.acknowledged < active.total
                and active.operation.progress.action not in _RECOVERY_ACTIONS
            ):
                try:
                    classification = _native(metadata, active).classify(
                        active.action(active.acknowledged)
                    )
                except (ContentError, StoreError) as error:
                    blocker = _blocker(error)
                    classification = PairClass.UNVERIFIED
                if classification is PairClass.UNVERIFIED and blocker is None:
                    blocker = PauseReason.PAIR_UNVERIFIED
            return ApplicationInspection(
                active.operation,
                active.acknowledged,
                active.total,
                classification,
                blocker,
            )

    def inspect_pair(
        self, space: WorkspaceId, key: bytes, ordinal: int
    ) -> AppliedPair | None:
        _workspace_id(space)
        _key(key)
        if type(ordinal) is not int or not 0 <= ordinal < 8192:
            raise ValueError("invalid restore action ordinal")
        metadata = self._metadata
        with metadata._reader():
            with metadata._connection() as db:
                active = _lookup(metadata, db, space, key)
                if active is None:
                    return None
                row = _read_row(db, active, ordinal)
            return None if row is None else _load_pair(metadata, active, row)

    def inspect_recovery(
        self, space: WorkspaceId, key: bytes
    ) -> RestoreRecoveryInspection | None:
        applying = self.inspect_application(space, key)
        return (
            super().inspect_recovery(space, key)
            if applying is None
            else RestoreRecoveryInspection(applying.operation, applying.blocker)
        )


class RestoreApplyingStore(RestorePreparedStore):
    """Execute at most one verified native action per Applying request."""

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _ApplyingWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_ApplyingWriterMetadata.open(path, repository, timeout=timeout))

    def begin_applying(
        self,
        space: WorkspaceId,
        *,
        key: bytes,
        confirmation: RestoreConfirmation,
        expected_serial: int,
    ) -> RestoreOperation:
        """Persist the caller's exact confirmation before any native action."""
        _key(key)
        _expected_serial(expected_serial)
        if type(confirmation) is not RestoreConfirmation:
            raise TypeError("explicit RestoreConfirmation required")
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                active = _required(metadata, db, space, key)
            if confirmation != _confirmation(active.prepared):
                raise StoreError(
                    "RequestMismatch",
                    "confirmation differs from the original staged Plan",
                )
            if active.started is not None:
                if expected_serial + 1 != active.started.progress.serial:
                    raise StoreError(
                        "RequestMismatch",
                        "Applying replay needs the original Prepared serial",
                    )
                self._seal_replay()
                return active.started
            if (
                expected_serial != active.operation.progress.serial
                or active.operation.progress.phase is not OperationPhase.PREPARED
            ):
                raise StoreError("Stale", "Applying needs the exact Prepared serial")
            started = _event(active, OperationAction.APPLY)
            _check_reserved(active.state, active.inputs, active.prepared)
            _verify(metadata, active.inputs, active.prepared.staged)
            with metadata._transaction("restore-applying") as db:
                _equal(metadata, db, space, key, active)
                db.execute(
                    "INSERT INTO restore_applying VALUES(?,?,?,?)",
                    (
                        started.identity.raw,
                        started.progress.serial,
                        confirmation.encode(metadata.repository, space),
                        active.total,
                    ),
                )
                _append(db, started)
            return started

    def apply_next(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> ApplyResult:
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                active = _required(metadata, db, space, key)
                if active.started is None:
                    raise StoreError(
                        "RecoveryRequired",
                        "restore needs committed explicit confirmation",
                    )
                current = active.operation
                replay = (
                    _at_serial(db, current, expected_serial + 1)
                    if expected_serial < current.progress.serial
                    else None
                )
                row = None
                if replay is not None:
                    if (
                        replay.progress.action
                        not in (
                            OperationAction.APPLY_ACK,
                            OperationAction.APPLY_PAUSE,
                        )
                        or replay.progress.reason is PauseReason.CANCEL_REQUESTED
                    ):
                        raise StoreError(
                            "Stale", "original serial has a different transition"
                        )
                    if replay.progress.action is OperationAction.APPLY_ACK:
                        raw = db.execute(
                            """SELECT ordinal,serial,digest,state,observation,wire FROM restore_applied_pair
                               WHERE operation=? AND serial=?""",
                            (current.identity.raw, replay.progress.serial),
                        ).fetchone()
                        if raw is None:
                            raise StoreError(
                                "InvalidStore",
                                "Applying acknowledgment lacks its proof",
                            )
                        row = _ProofRow(*raw)
            if replay is not None:
                self._seal_replay()
                return ApplyResult(
                    replay, None if row is None else _load_pair(metadata, active, row)
                )
            if expected_serial != current.progress.serial:
                raise StoreError("Stale", "Applying needs the current serial")
            if current.progress.phase is not OperationPhase.APPLYING:
                raise StoreError(
                    "RecoveryRequired",
                    "restore must requalify its paused pre- or post-pair",
                )
            if active.acknowledged == active.total:
                return ApplyResult(current, None)

            outcome = _event(active, OperationAction.APPLY_ACK)
            proof = None
            observation_id = None
            try:
                checkpoint = active.inputs.checkpoint
                for root in {
                    checkpoint.working,
                    checkpoint.target,
                    checkpoint.baseline,
                }:
                    metadata._verify(root)
                proof = _native(metadata, active).advance(
                    active.action(active.acknowledged),
                    outcome.progress.serial,
                )
                observation_id = _publish_observation(metadata, proof.observation)
            except (ContentError, StoreError, OSError) as error:
                outcome = _event(
                    active, OperationAction.APPLY_PAUSE, reason=_blocker(error)
                )
            with metadata._transaction("restore-action") as db:
                _equal(metadata, db, space, key, active)
                if proof is not None and observation_id is not None:
                    db.execute(
                        "INSERT INTO restore_applied_pair VALUES(?,?,?,?,?,?,?)",
                        (
                            current.identity.raw,
                            proof.ordinal,
                            proof.serial,
                            proof.digest,
                            proof.state.raw,
                            observation_id.raw,
                            proof.wire,
                        ),
                    )
                _append(db, outcome)
            return ApplyResult(outcome, proof if observation_id is not None else None)

    def resume_applying(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        """Requalify the same action and authority before resuming a paused operation."""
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
            if replay is not None:
                if replay.progress.action is not OperationAction.APPLY_RESUME:
                    raise StoreError(
                        "Stale", "original serial has a different transition"
                    )
                self._seal_replay()
                return replay
            if (
                current.progress.serial != expected_serial
                or current.progress.action is not OperationAction.APPLY_PAUSE
            ):
                raise StoreError("Stale", "resume needs the current Applying pause")
            outcome = _event(active, OperationAction.APPLY_RESUME)
            if active.acknowledged == active.total:
                if current.progress.reason is not PauseReason.CANCEL_REQUESTED:
                    raise StoreError(
                        "InvalidStore", "Applying pause lacks an outstanding action"
                    )
                _check_reserved(active.state, active.inputs, active.prepared)
                NativeMaterialization(
                    metadata,
                    active.inputs,
                    active.prepared.staged,
                    physical=_confirmed_projection(metadata, active),
                ).verify(
                    active.inputs.checkpoint.target,
                    tuple(active.action(ordinal) for ordinal in range(active.total)),
                    sync=False,
                )
            elif (
                _native(metadata, active).classify(active.action(active.acknowledged))
                is PairClass.UNVERIFIED
            ):
                raise StoreError(
                    "RecoveryRequired",
                    "paused action still lacks an exact pre- or post-pair",
                )
            with metadata._transaction("restore-action") as db:
                _equal(metadata, db, space, key, active)
                _append(db, outcome)
            return outcome
