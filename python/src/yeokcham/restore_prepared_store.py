"""Seal private staging and admit Prepared under the original restore key."""

import os
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self

from . import _attachment_linux as native
from . import codec, restore_prepared_schema
from . import observation as obs
from .attached_observation import observe_attached
from .attachment_control import NativeKey
from .attachment_reader import _AttachmentMetadata
from .attachment_writer import _native_errors, _store_overlap
from .detached_store import SpaceState
from .errors import Code, ContentError
from .identities import CaptureId, RecordId, RepositoryId, WorkspaceId
from .object_files import StoreError
from .observation import DEFAULT_LIMITS, ObservationEvidence, ObservationLimits, RawPath
from .private_store import MAX_SEQUENCE, _key, _workspace_id
from .restore_ignore import (
    check_fixed_preimage,
    check_fixed_scope,
    check_rule_visibility,
    hidden_paths,
    retained_rules,
)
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
    _blocker,
    _inputs,
    _lookup_operation,
    _same_preimage,
)
from .restore_retention_store import (
    RestoreRetentionReader,
    RestoreRetentionStore,
    _lookup_checkpoint,
    _RetentionReaderMetadata,
    _RetentionWriterMetadata,
)
from .restore_selection import compose_restore
from .restore_stage import (
    ActionPath,
    PrivateStage,
    StageState,
    action_paths,
    check_stage_capacity,
    load_state,
    surveyed,
)
from .restore_staged_plan import (
    StagedPlanId,
    StagedRestore,
    StageInputs,
    StalePreimage,
    build_plan,
    check_observation_budget,
    decode_plan,
    encode_actions,
    stored_observation_limits,
)


@dataclass(frozen=True)
class PreparedRestore:
    operation: RestoreOperation
    staged: StagedRestore
    reserved_sequence: int | None


class RestorePreviewStale(StoreError):
    def __init__(
        self,
        target: CaptureId,
        paths: tuple[RawPath, ...] = (),
        record: RecordId | None = None,
        carry: bool = False,
    ) -> None:
        self.target = target
        self.paths = paths
        self.record = record
        self.carry = carry
        super().__init__("Stale", "Space preimage changed")


@dataclass(frozen=True)
class _Scope:
    working: StageState
    target: StageState
    paths: tuple[ActionPath, ...]
    affected: tuple[RawPath, ...]


class _PreparedReaderMetadata(_RetentionReaderMetadata):
    profile = restore_prepared_schema.PROFILE
    _marker_prefix = restore_prepared_schema.MARKER
    _expected_schema = staticmethod(restore_prepared_schema.expected_schema)


class _PreparedWriterMetadata(_RetentionWriterMetadata):
    profile = restore_prepared_schema.PROFILE
    _marker_prefix = restore_prepared_schema.MARKER
    _expected_schema = staticmethod(restore_prepared_schema.expected_schema)
    _install_schema = staticmethod(restore_prepared_schema.install)
    _active_owner = "restore_prepared"

    def _require_unowned(
        self, connection: sqlite3.Connection, space: WorkspaceId
    ) -> None:
        if connection.execute(
            f"SELECT 1 FROM {self._active_owner} WHERE space=?", (space.raw,)
        ).fetchone():
            raise StoreError("Busy", "Prepared restore owns the Space")


def _stage_inputs(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    operation: RestoreOperation,
    capture_key: bytes,
    *,
    limits: ObservationLimits = DEFAULT_LIMITS,
) -> tuple[SpaceState, StageInputs]:
    saved = _lookup_checkpoint(db, operation, capture_key)
    if saved is None:
        raise ContentError(Code.UNAVAILABLE, "restore safety checkpoint not found")
    current, attachment = _inputs(metadata, db, operation)
    if limits not in (DEFAULT_LIMITS, metadata._restore_observation_limits):
        raise ContentError(
            Code.INVALID_CONTENT, "restore observation limits for profile"
        )
    rules = prior = None
    if metadata._fixed_restore_ignore:
        rules = retained_rules(saved.target, metadata._files.read)
        prior = retained_rules(
            saved.working, metadata._files.read, include_inert=rules is not None
        )
        if rules is None and prior is not None:
            rules = retained_rules(
                saved.target, metadata._files.read, include_inert=True
            )
    return current, StageInputs(
        operation,
        attachment,
        saved,
        compact_observation=metadata._compact_restore_observation,
        ignore_rules=rules,
        limits=limits,
        before_rules=prior if prior != rules else None,
        hidden_on_restore=hidden_paths(
            saved.working, metadata._files.read, prior, rules
        ),
        revealed_on_restore=hidden_paths(
            saved.target, metadata._files.read, rules, prior
        ),
    )


def _lookup_stage(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    operation: RestoreOperation,
) -> tuple[StagedRestore, StageInputs, SpaceState] | None:
    row = db.execute(
        """SELECT capture_key,serial,id,generation,observation,actions,plan
           FROM restore_staged WHERE operation=?""",
        (operation.identity.raw,),
    ).fetchone()
    if row is None:
        return None
    try:
        state, inputs = _stage_inputs(
            metadata, db, operation, row[0], limits=stored_observation_limits(row[4])
        )
        staged = decode_plan(inputs, *row[2:])
        if row[1] != staged.serial:
            raise ValueError("restore stage serial differs from checkpoint")
    except (ContentError, TypeError, ValueError) as error:
        raise StoreError("InvalidStore", f"invalid staged Plan: {error}") from error
    return staged, inputs, state


def _lookup_prepared(
    db: sqlite3.Connection,
    operation: RestoreOperation,
    staged: StagedRestore | None,
) -> PreparedRestore | None:
    row = db.execute(
        "SELECT space,plan,serial,reserved_seq FROM restore_prepared WHERE operation=?",
        (operation.identity.raw,),
    ).fetchone()
    if row is None:
        if operation.progress.phase in (
            OperationPhase.PREPARED,
            OperationPhase.APPLYING,
            OperationPhase.MATERIALIZED,
            OperationPhase.COMMITTED,
            OperationPhase.COMPLETED,
            OperationPhase.CANCELLED,
        ) or operation.progress.action in (
            OperationAction.APPLY_PAUSE,
            OperationAction.MATERIALIZE_PAUSE,
            OperationAction.COMMIT_PAUSE,
            OperationAction.COMPLETE_PAUSE,
            OperationAction.CANCEL_PAUSE,
            *_RECOVERY_ACTIONS,
        ):
            raise StoreError(
                "InvalidStore", "Prepared operation lacks its ownership row"
            )
        return None
    serial = row[2]
    if (
        staged is None
        or row[:2]
        != (
            operation.plan.intent.workspace.raw,
            staged.identity.raw,
        )
        or type(serial) is not int
        or not staged.serial < serial <= operation.progress.serial
    ):
        raise StoreError(
            "InvalidStore", "Prepared owner differs from its Plan and event"
        )
    prepared = _at_serial(db, operation, serial)
    if prepared.progress.action is not OperationAction.PREPARE:
        raise StoreError("InvalidStore", "Prepared owner lacks the Prepared event")
    return PreparedRestore(prepared, staged, row[3])


def _require_pending(
    operation: RestoreOperation, state: SpaceState, serial: int
) -> None:
    if (
        operation.progress.serial != serial
        or operation.progress.phase is not OperationPhase.PENDING_PREPARATION
    ):
        raise StoreError("Stale", "restore operation needs the current pending serial")
    if not _same_preimage(operation, state):
        _stale_preview(operation)


def _stale_preview(operation: RestoreOperation) -> None:
    intent = operation.plan.intent
    raise RestorePreviewStale(
        intent.target,
        operation.plan.paths,
        None if intent.accepted is None else intent.accepted[0],
        intent.carry is not None,
    )


def _expected_serial(value: int) -> None:
    if type(value) is not int or not 0 <= value <= MAX_SERIAL:
        raise ValueError("invalid restore operation serial")


def _scope(metadata: _AttachmentMetadata, inputs: StageInputs) -> _Scope:
    checkpoint = inputs.checkpoint
    resolve = metadata._files.read
    plan = inputs.operation.plan
    if plan.paths:
        exact, _ = compose_restore(
            checkpoint.working, plan.intent.target_state, resolve, plan.paths
        )
        if exact != checkpoint.target:
            raise StoreError(
                "InvalidStore", "scoped restore result differs from the selected files"
            )
    elif plan.intent.carry is not None:
        from .checkout_update import UpdateConflicts, merge_update

        choices = plan.carry_choices
        assert choices is not None
        try:
            result = merge_update(
                plan.intent.carry[0],
                plan.intent.materialization_state,
                checkpoint.working,
                resolve,
                choices,
            )
        except UpdateConflicts as error:
            raise StoreError(
                "InvalidStore", "staged update has unresolved choices"
            ) from error
        if result.state != checkpoint.target:
            raise StoreError(
                "InvalidStore", "staged update differs from its exact merge"
            )
    working = load_state(checkpoint.working, resolve, limits=inputs.limits)
    target = load_state(
        checkpoint.target,
        resolve,
        target=True,
        copy_ignore_bytes=inputs.ignore_rules is not None,
        limits=inputs.limits,
    )
    if inputs.ignore_rules is not None and retained_rules(
        checkpoint.working, resolve, include_inert=True
    ) != (inputs.ignore_rules if inputs.before_rules is None else inputs.before_rules):
        raise ContentError(
            Code.INTEGRITY, "restore rules are not retained in the working State"
        )
    if checkpoint.baseline not in (checkpoint.working, checkpoint.target):
        metadata._verify(checkpoint.baseline)
    paths, affected = action_paths(working, target)
    hidden = inputs.hidden_on_restore
    if hidden:
        retained = {action.path for action in paths if action.after is None}
        if any(
            not any(path[:size] in retained for size in range(1, len(path) + 1))
            for path in hidden
        ):
            raise ContentError(
                Code.INTEGRITY, "retained rules hide paths outside a removed subtree"
            )
        # Hidden subtrees stay in place, including members outside the snapshot.
        paths = tuple(action for action in paths if action.path not in hidden)
        affected = tuple(path for path in affected if path not in hidden)
    revealed = inputs.revealed_on_restore
    if revealed:
        created = {action.path for action in paths if action.before is None}
        if any(
            not any(path[:size] in created for size in range(1, len(path) + 1))
            for path in revealed
        ):
            raise ContentError(
                Code.INTEGRITY, "retained rules reveal paths outside an absent subtree"
            )
        # Publish the matching programs before creating formerly ignored paths.
        paths = tuple(sorted(paths, key=lambda action: action.path[-1] != obs._IGNORE))
    if inputs.limits != DEFAULT_LIMITS:
        check_stage_capacity(paths, resolve)
    check_fixed_scope(
        inputs.ignore_rules,
        paths,
        target,
        before_rules=inputs.before_rules,
        revealed=revealed,
    )
    check_observation_budget(inputs, working, target, paths)
    return _Scope(working, target, paths, affected)


def _private_stage(metadata: _AttachmentMetadata, inputs: StageInputs) -> PrivateStage:
    claim, seal = inputs.attachment.claim, inputs.attachment.seal
    assert seal is not None
    with _native_errors():
        _store_overlap(metadata.path, claim.parent, claim.staging)
    return PrivateStage(metadata._files, inputs.operation.identity, seal.root)


def _private(metadata: _AttachmentMetadata, inputs: StageInputs) -> PrivateStage:
    stage = _private_stage(metadata, inputs)
    claim, seal = inputs.attachment.claim, inputs.attachment.seal
    assert seal is not None
    placement = native.inspect(claim, seal, metadata._protected_directories())
    if placement is not native.Placement.DESTINATION:
        raise StoreError(
            "RecoveryRequired", f"restore attachment placement: {placement.value}"
        )
    return stage


def _survey_plan(
    metadata: _AttachmentMetadata,
    inputs: StageInputs,
    scope: _Scope,
    private: PrivateStage,
    leaf: bytes,
    generation: NativeKey,
    nonce: bytes,
    *,
    existing: StagedRestore | None = None,
    sync: bool = False,
    historical_inputs: StageInputs | None = None,
) -> StagedRestore:
    staged = private.survey(leaf, generation)
    if sync:
        private.sync(leaf, generation, staged)
    seal = inputs.attachment.seal
    assert seal is not None
    with observe_attached(
        inputs.attachment.claim,
        seal,
        include_native_keys=True,
        limits=inputs.limits,
        protected=metadata._protected_directories(),
        fixed_rules=inputs.before_rules or inputs.ignore_rules,
    ) as live:
        observed = surveyed(live)
        if inputs.before_rules is not None:
            check_rule_visibility(
                inputs.before_rules,
                inputs.ignore_rules,
                observed.evidence,
                paths=scope.paths,
                hidden=inputs.hidden_on_restore,
            )
        check_fixed_preimage(inputs.ignore_rules, scope.paths, observed.evidence)
        proof_stage = staged
        proof_generation = generation
        if historical_inputs is not None:
            assert existing is not None
            proof_generation = existing.stage
            observed = replace(
                observed,
                evidence=_proof_scope(observed.evidence, generation, proof_generation),
            )
            proof_stage = replace(
                staged,
                evidence=_proof_scope(staged.evidence, generation, proof_generation),
            )
        result = build_plan(
            historical_inputs or inputs,
            nonce,
            observed,
            scope.working,
            proof_stage,
            proof_generation,
            scope.paths,
            scope.affected,
            historical=existing,
        )
    if existing is not None and result != existing:
        raise ContentError(Code.INTEGRITY, "staged Plan pre-pairs changed")
    again = private.survey(leaf, generation)
    if (
        again.snapshot != staged.snapshot
        or again.evidence.root != staged.evidence.root
        or again.evidence.entries != staged.evidence.entries
    ):
        raise ContentError(Code.INTEGRITY, "native stage changed during live survey")
    return result


def _proof_scope(
    evidence: ObservationEvidence, actual: NativeKey, original: NativeKey
) -> ObservationEvidence:
    def key(native_key: NativeKey | None) -> NativeKey:
        if native_key is None or native_key.scope != actual.scope:
            raise ContentError(
                Code.INTEGRITY, "restore projection native scope differs"
            )
        return replace(
            native_key,
            boot=original.boot,
            mount=original.mount,
            major=original.major,
            minor=original.minor,
        )

    return replace(
        evidence,
        root_key=key(evidence.root_key),
        entries=tuple(replace(entry, key=key(entry.key)) for entry in evidence.entries),
    )


def _verify(
    metadata: _AttachmentMetadata,
    inputs: StageInputs,
    staged: StagedRestore,
    *,
    publish: bool = False,
    cancellation_projection: tuple[StageInputs, NativeKey] | None = None,
) -> None:
    historical = None
    generation = staged.stage
    if cancellation_projection is not None:
        if publish:
            raise ValueError("a historical projection only verifies cancellation")
        historical = inputs
        inputs, generation = cancellation_projection
    scope = _scope(metadata, inputs)
    private = _private(metadata, inputs)
    leaf = private.locate(staged.nonce)
    if publish:
        if leaf != b"0":
            _survey_plan(
                metadata,
                inputs,
                scope,
                private,
                leaf,
                staged.stage,
                staged.nonce,
                existing=staged,
            )
        private.publish(leaf, staged.stage)
    elif leaf != b"0":
        raise StoreError("RecoveryRequired", "Prepared native stage is unpublished")
    _survey_plan(
        metadata,
        inputs,
        scope,
        private,
        b"0",
        generation,
        staged.nonce,
        existing=staged,
        sync=publish,
        historical_inputs=historical,
    )


def _prepared_next(
    inputs: StageInputs,
    prepared: PreparedRestore,
    recovery_reservation: int | None = None,
) -> int | None:
    intent = inputs.operation.plan.intent
    checkpoint = inputs.checkpoint
    reserve = (
        None if checkpoint.working == checkpoint.baseline else intent.next_sequence
    )
    if prepared.reserved_sequence != reserve or (
        checkpoint.working != checkpoint.baseline and reserve is None
    ):
        raise StoreError(
            "InvalidStore", "Prepared safety reservation differs from the Plan"
        )
    next_sequence = (
        intent.next_sequence
        if reserve is None
        else (None if reserve == MAX_SEQUENCE - 1 else reserve + 1)
    )
    if recovery_reservation is None:
        return next_sequence
    if (
        next_sequence is None
        or not next_sequence <= recovery_reservation < MAX_SEQUENCE
    ):
        raise StoreError(
            "InvalidStore", "Recovery reservation differs from the Prepared allocator"
        )
    return (
        None if recovery_reservation == MAX_SEQUENCE - 1 else recovery_reservation + 1
    )


def _check_reserved(
    state: SpaceState, inputs: StageInputs, prepared: PreparedRestore
) -> None:
    next_sequence = _prepared_next(inputs, prepared)
    intent = inputs.operation.plan.intent
    if (state.version, state.cursor, state.next_sequence) != (
        intent.version,
        intent.source,
        next_sequence,
    ):
        raise StoreError("Stale", "Prepared Space preimage changed")


class RestorePreparedReader(RestoreRetentionReader):
    """Read durable staging and check whether Prepared still has exact pre-pairs."""

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _PreparedReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_staged(self, space: WorkspaceId, key: bytes) -> StagedRestore | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            op = _lookup_operation(metadata, db, space, key)
            found = None if op is None else _lookup_stage(metadata, db, op)
            return None if found is None else found[0]

    def inspect_prepared(
        self, space: WorkspaceId, key: bytes
    ) -> PreparedRestore | None:
        return self._prepared(space, key, verify=False)

    def verify_prepared(self, space: WorkspaceId, key: bytes) -> PreparedRestore | None:
        """Recheck physical pre-pairs and closures independently of the durable phase."""
        return self._prepared(space, key, verify=True)

    def _prepared(
        self, space: WorkspaceId, key: bytes, *, verify: bool
    ) -> PreparedRestore | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader():
            with metadata._connection() as db:
                op = _lookup_operation(metadata, db, space, key)
                if op is None:
                    return None
                found = _lookup_stage(metadata, db, op)
                result = _lookup_prepared(db, op, None if found is None else found[0])
            if verify and result is not None:
                assert found is not None
                staged, inputs, state = found
                _check_reserved(state, inputs, result)
                _verify(metadata, inputs, staged)
            return result

    def inspect_recovery(
        self, space: WorkspaceId, key: bytes
    ) -> RestoreRecoveryInspection | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader():
            with metadata._connection() as db:
                op = _lookup_operation(metadata, db, space, key)
                if op is None:
                    return None
                if (
                    op.progress.phase is OperationPhase.CANCELLED
                    or op.progress.action
                    in (
                        OperationAction.CANCEL_PAUSE,
                        *_RECOVERY_ACTIONS,
                    )
                ):
                    return RestoreRecoveryInspection(op, op.progress.reason)
                found = None
                if op.progress.phase is OperationPhase.PREPARED:
                    found = _lookup_stage(metadata, db, op)
                    prepared = _lookup_prepared(
                        db, op, None if found is None else found[0]
                    )
                else:
                    state, attachment = _inputs(metadata, db, op)
            if found is None:
                return RestoreRecoveryInspection(
                    op, _blocker(metadata, op, state, attachment)
                )
            staged, inputs, state = found
            assert prepared is not None
            blocker: PauseReason | None
            try:
                _check_reserved(state, inputs, prepared)
                _verify(metadata, inputs, staged)
            except ContentError as error:
                blocker = {
                    Code.UNAVAILABLE: PauseReason.STATE_UNAVAILABLE,
                    Code.RESOURCE_LIMIT: PauseReason.STATE_UNVERIFIED,
                }.get(error.code, PauseReason.STAGE_UNVERIFIED)
            except (StoreError, OSError) as error:
                if isinstance(error, StoreError) and error.code == "InvalidStore":
                    raise
                blocker = (
                    PauseReason.SPACE_CHANGED
                    if isinstance(error, StoreError) and error.code == "Stale"
                    else PauseReason.STAGE_UNVERIFIED
                )
            else:
                blocker = None
            return RestoreRecoveryInspection(op, blocker)


class RestorePreparedStore(RestoreRetentionStore):
    """Stage a restore and commit Prepared without changing the ordinary tree."""

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _PreparedWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_PreparedWriterMetadata.open(path, repository, timeout=timeout))

    def stage_restore(
        self,
        space: WorkspaceId,
        *,
        key: bytes,
        capture_key: bytes,
        expected_serial: int,
    ) -> StagedRestore:
        """Seal one Plan with the exact checkpoint and original native preimages."""
        _key(key)
        _key(capture_key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                op = _lookup_operation(metadata, db, space, key)
                if op is None:
                    raise ContentError(
                        Code.UNAVAILABLE, "restore operation not found for original key"
                    )
                found = _lookup_stage(metadata, db, op)
                if found is None:
                    metadata._require_in_place_binding(db, space, op.plan.intent.rebind)
                    metadata._require_unowned(db, space)
                    state, inputs = _stage_inputs(metadata, db, op, capture_key)
                    _require_pending(op, state, expected_serial)
                    if inputs.checkpoint.serial != expected_serial:
                        raise StoreError(
                            "Stale", "staging requires a checkpoint at this serial"
                        )
            if found is not None:
                existing = found[0]
                if (existing.capture_key, existing.serial) != (
                    capture_key,
                    expected_serial,
                ):
                    raise StoreError(
                        "RequestMismatch",
                        "original key already has another staged Plan",
                    )
                self._seal_replay()
                return existing

            try:
                scope = _scope(metadata, inputs)
            except ContentError as error:
                if (
                    error.code is not Code.RESOURCE_LIMIT
                    or metadata._restore_observation_limits == inputs.limits
                ):
                    raise
                inputs = replace(inputs, limits=metadata._restore_observation_limits)
                scope = _scope(metadata, inputs)
            nonce = os.urandom(16)
            private = _private(metadata, inputs)
            generation = private.build(nonce, scope.target, scope.paths)
            leaf = private.candidate(nonce)
            staged = _survey_plan(
                metadata, inputs, scope, private, leaf, generation, nonce, sync=True
            )
            with metadata._transaction("restore-stage") as db:
                if _lookup_operation(metadata, db, space, key) != op or _stage_inputs(
                    metadata, db, op, capture_key, limits=inputs.limits
                ) != (state, inputs):
                    raise StoreError(
                        "Stale", "restore context changed before stage COMMIT"
                    )
                db.execute(
                    "INSERT INTO restore_staged VALUES(?,?,?,?,?,?,?,?)",
                    (
                        op.identity.raw,
                        staged.identity.raw,
                        capture_key,
                        expected_serial,
                        codec.encode(generation.value()),
                        staged.observation,
                        encode_actions(staged.actions),
                        staged.plan,
                    ),
                )
            private.publish(leaf, generation)
            _survey_plan(
                metadata,
                inputs,
                scope,
                private,
                b"0",
                generation,
                nonce,
                existing=staged,
            )
            return staged

    def prepare_restore(
        self,
        space: WorkspaceId,
        *,
        key: bytes,
        plan: StagedPlanId,
        expected_serial: int,
    ) -> PreparedRestore:
        """Commit exclusive Prepared ownership after fresh native requalification."""
        _key(key)
        _expected_serial(expected_serial)
        if type(plan) is not StagedPlanId:
            raise TypeError("StagedPlanId required")
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                op = _lookup_operation(metadata, db, space, key)
                found = None if op is None else _lookup_stage(metadata, db, op)
                if op is None or found is None:
                    raise ContentError(
                        Code.UNAVAILABLE,
                        "restore staged Plan not found for original key",
                    )
                staged, inputs, state = found
                if staged.identity != plan:
                    raise StoreError(
                        "RequestMismatch", "original key names a different staged Plan"
                    )
                prepared = _lookup_prepared(db, op, staged)
                if prepared is None:
                    metadata._require_in_place_binding(db, space, op.plan.intent.rebind)
                    metadata._require_unowned(db, space)
                    _require_pending(op, state, expected_serial)
            if prepared is not None:
                if prepared.operation.progress.serial != expected_serial + 1:
                    raise StoreError(
                        "RequestMismatch",
                        "Prepared replay requires the original serial",
                    )
                self._seal_replay()
                return prepared

            reserve = (
                state.next_sequence
                if inputs.checkpoint.working != inputs.checkpoint.baseline
                else None
            )
            if (
                state.version == MAX_SEQUENCE
                or expected_serial == MAX_SERIAL
                or (
                    inputs.checkpoint.working != inputs.checkpoint.baseline
                    and reserve is None
                )
            ):
                raise StoreError(
                    "Exhausted", "restore sequence, version or serial exhausted"
                )
            try:
                _verify(metadata, inputs, staged, publish=True)
            except StalePreimage as error:
                if not op.plan.paths and op.plan.intent.accepted is None:
                    raise
                intent = op.plan.intent
                raise RestorePreviewStale(
                    intent.target,
                    op.plan.paths,
                    None if intent.accepted is None else intent.accepted[0],
                    intent.carry is not None,
                ) from error
            progress = OperationProgress(
                expected_serial + 1, OperationAction.PREPARE, OperationPhase.PREPARED
            )
            result = replace(op, progress=progress)
            with metadata._transaction("restore-prepared") as db:
                if (
                    _lookup_operation(metadata, db, space, key) != op
                    or _lookup_stage(metadata, db, op) != found
                ):
                    raise StoreError(
                        "Stale", "restore context changed before Prepared COMMIT"
                    )
                db.execute(
                    "INSERT INTO restore_prepared VALUES(?,?,?,?,?)",
                    (op.identity.raw, space.raw, plan.raw, progress.serial, reserve),
                )
                _append(db, result)
            return PreparedRestore(result, staged, reserve)
