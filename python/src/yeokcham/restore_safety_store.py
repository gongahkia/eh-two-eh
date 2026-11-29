"""Draft and confirm Restore safety State under the original paused owner."""

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import codec, restore_safety_schema
from .attachment_control import NativeKey, _array
from .attachment_reader import _AttachmentMetadata
from .attachment_writer import _native_errors
from .errors import ContentError
from .identities import ContentId, RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError
from .observation import DEFAULT_LIMITS, RawPath
from .private_store import MAX_SEQUENCE, _key, _workspace_id
from .restore_apply_control import decode_action_wire, decode_image, decode_path
from .restore_applying_store import (
    _Application,
    _equal,
    _lookup,
    _ProofRow,
    _publish_observation,
    _read_evidence,
    _required,
)
from .restore_ignore import check_fixed_preimage, check_fixed_scope
from .restore_keep_done_store import (
    RestoreKeepDoneReader,
    RestoreKeepDoneStore,
    _KeepDoneReaderMetadata,
    _KeepDoneWriterMetadata,
)
from .restore_materialized_store import _event, _verify_closures
from .restore_numbered_retention import (
    capture_numbered_stages,
    prior_numbered_stages,
    verify_numbered_stages,
)
from .restore_operation_progress import OperationAction, OperationPhase
from .restore_operation_store import _append
from .restore_prepared_store import _expected_serial, _private_stage
from .restore_recovery_control import RecoveryConfirmation, RecoveryIntent, RecoveryMode
from .restore_recovery_native import stage_digest, survey_recovery
from .restore_recovery_store import (
    RecoveryDraft,
    RecoveryGeneration,
    _confirmation,
    _draft,
    _generation,
    _inputs,
    _projection,
    _requalify,
    _require_pause,
    _save_numbered_stages,
)
from .restore_safety_native import (
    safety_projection,
    safety_stage_digest,
    survey_safety_stage,
)
from .restore_stage import (
    PrivateStage,
    action_paths,
    check_stage_capacity,
    load_state,
    stage_objects,
)
from .restore_staged_plan import (
    _actions,
    _decode_control,
    check_observation_budget,
    decode_observation,
)


@dataclass(frozen=True)
class SafetyPlan:
    draft: RecoveryDraft
    stage: NativeKey
    staged_state: SnapshotId
    staged_evidence: ContentId
    staged_digest: bytes

    @property
    def intent(self) -> RecoveryIntent:
        return self.draft.intent

    @property
    def candidate(self) -> bytes:
        return PrivateStage.candidate(self.intent.nonce)


class _SafetyReaderMetadata(_KeepDoneReaderMetadata):
    profile = restore_safety_schema.PROFILE
    _marker_prefix = restore_safety_schema.MARKER
    _expected_schema = staticmethod(restore_safety_schema.expected_schema)


class _SafetyWriterMetadata(_KeepDoneWriterMetadata):
    profile = restore_safety_schema.PROFILE
    _marker_prefix = restore_safety_schema.MARKER
    _expected_schema = staticmethod(restore_safety_schema.expected_schema)
    _install_schema = staticmethod(restore_safety_schema.install)


def _stage_row(plan: SafetyPlan) -> tuple[object, ...]:
    intent = plan.intent
    return (
        intent.operation.raw,
        intent.paused_serial,
        intent.generation,
        intent.identity.raw,
        codec.encode(plan.stage.value()),
        plan.staged_state.raw,
        plan.staged_evidence.raw,
        plan.staged_digest,
    )


def _read_plan(
    db: sqlite3.Connection, context: _Application, draft: RecoveryDraft
) -> SafetyPlan:
    intent = draft.intent
    row = db.execute(
        """SELECT operation,paused_serial,generation,intent,native,state,evidence,evidence_digest
           FROM restore_safety_stage WHERE operation=? AND paused_serial=?""",
        (context.operation.identity.raw, intent.paused_serial),
    ).fetchone()
    if row is None or intent.mode is not RecoveryMode.RESTORE_SAFETY:
        raise StoreError("InvalidStore", "Restore safety State lacks its exact stage")
    try:
        plan = SafetyPlan(
            draft,
            NativeKey.parse(_decode_control(row[4]), kind=2),
            SnapshotId(row[5]),
            ContentId(row[6]),
            row[7],
        )
        if (
            row != _stage_row(plan)
            or plan.staged_digest not in intent.evidence
            or plan.stage == context.prepared.staged.stage
            or plan.stage.scope != context.prepared.staged.stage.scope
        ):
            raise ValueError("Safety stage differs from its exact Recovery intent")
        for ordinal, wire in enumerate(intent.actions):
            decode_action_wire(
                wire, intent.operation, intent.generation, ordinal, plan.stage
            )
        return plan
    except (ContentError, TypeError, ValueError) as error:
        raise StoreError(
            "InvalidStore", f"invalid Restore safety State stage: {error}"
        ) from error


def _reservation(
    context: _Application, source: SnapshotId, available: int | None
) -> int | None:
    intent = context.operation.plan.intent
    if intent.version == MAX_SEQUENCE:
        raise StoreError("Exhausted", "Space version exhausted")
    if source in (intent.source_state, context.inputs.checkpoint.working):
        return None
    if available is None:
        raise StoreError(
            "Exhausted", "no sequence available for the displaced Recovery State"
        )
    return available


def _verify_safety(
    metadata: _AttachmentMetadata,
    context: _Application,
    plan: SafetyPlan,
    number: int,
    pairs: tuple[_ProofRow, ...],
    earlier: tuple[bytes, ...],
    *,
    published: bool = False,
) -> None:
    draft = plan.draft
    intent = draft.intent
    _reservation(context, draft.observed_state, context.state.next_sequence)
    metadata._verify(plan.staged_state)
    retained = _read_evidence(metadata, plan.staged_evidence)
    if safety_stage_digest(retained) != plan.staged_digest:
        raise StoreError(
            "InvalidStore", "pinned Safety stage evidence differs from its digest"
        )
    resolve = metadata._files.read
    source = load_state(draft.observed_state, resolve, limits=context.inputs.limits)
    target = load_state(
        intent.safety,
        resolve,
        target=True,
        copy_ignore_bytes=context.inputs.ignore_rules is not None,
        limits=context.inputs.limits,
    )
    paths, affected = action_paths(source, target)
    check_fixed_scope(context.inputs.ignore_rules, paths, target)
    if context.inputs.limits != DEFAULT_LIMITS:
        check_stage_capacity(paths, resolve)
        check_observation_budget(context.inputs, source, target, paths)
    stage = survey_safety_stage(
        metadata, context, number, intent.nonce, plan.stage, paths, published=published
    )
    if (stage.snapshot, stage.evidence) != (plan.staged_state, retained):
        raise StoreError("Stale", "Safety stage changed before confirmation")
    observation = _requalify(
        metadata, context, draft, number, pairs, (*earlier, plan.staged_digest)
    )
    live_keys: dict[RawPath, NativeKey] = {(): context.inputs.binding.keys[-1]}
    for raw in _array(
        decode_observation(observation, compact=context.inputs.compact_observation)[11]
    ):
        path, image, _, _, _ = _array(raw, 5)
        live_keys[decode_path(path)] = decode_image(image).key
    again = survey_safety_stage(
        metadata,
        context,
        number,
        intent.nonce,
        plan.stage,
        paths,
        sync=False,
        published=published,
    )
    if (again.snapshot, again.evidence) != (stage.snapshot, stage.evidence):
        raise StoreError("Stale", "Safety stage changed during confirmation")
    verify_numbered_stages(metadata, context, draft.retained_stages)
    actions = _actions(
        context.inputs, paths, live_keys, again.keys, plan.stage, generation=number
    )
    if (affected, actions) != (intent.affected, intent.actions):
        raise StoreError(
            "InvalidStore",
            "Restore safety State action inventory differs from its plan",
        )


class RestoreSafetyReader(RestoreKeepDoneReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _SafetyReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_safety_plan(
        self, space: WorkspaceId, key: bytes, paused_serial: int
    ) -> SafetyPlan | None:
        _workspace_id(space)
        _key(key)
        _expected_serial(paused_serial)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            context = _lookup(metadata, db, space, key)
            if context is None:
                return None
            draft = _draft(db, context, paused_serial)
            if draft is None or draft.intent.mode is not RecoveryMode.RESTORE_SAFETY:
                return None
            return _read_plan(db, context, draft)


class RestoreSafetyStore(RestoreKeepDoneStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_SafetyWriterMetadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_SafetyWriterMetadata.open(path, repository, timeout=timeout))

    def prepare_restore_safety(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> SafetyPlan:
        """Pin all observed work and stage exact copies to restore the original safety State."""
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                existing = _draft(db, context, expected_serial)
                if existing is None:
                    _require_pause(db, context, expected_serial)
                    number, pairs, earlier = _inputs(db, context)
                    prior_stages = prior_numbered_stages(db, context, number)
                    replay = None
                elif existing.intent.mode is not RecoveryMode.RESTORE_SAFETY:
                    raise StoreError(
                        "RequestMismatch",
                        "original pause names a different Recovery mode",
                    )
                else:
                    replay = _read_plan(db, context, existing)
            if replay is not None:
                self._seal_replay()
                return replay

            _verify_closures(metadata, context, pairs)
            safety = context.inputs.checkpoint.working
            target = load_state(
                safety,
                metadata._files.read,
                target=True,
                copy_ignore_bytes=context.inputs.ignore_rules is not None,
                limits=context.inputs.limits,
            )
            captured = capture_numbered_stages(metadata, context, prior_stages)
            numbered = captured.stages
            with survey_recovery(
                metadata,
                context,
                numbered_keys=captured.retained_keys,
                pending_originals=captured.pending_originals,
                allow_rebind=number == 1,
            ) as survey:
                _reservation(context, survey.observed, context.state.next_sequence)
                source = load_state(
                    survey.observed, survey.live.resolve, limits=context.inputs.limits
                )
                paths, affected = action_paths(source, target)
                check_fixed_scope(context.inputs.ignore_rules, paths, target)
                if context.inputs.limits != DEFAULT_LIMITS:
                    check_stage_capacity(
                        paths,
                        lambda identity: (
                            survey.live.resolve(identity)
                            or metadata._files.read(identity)
                        ),
                    )
                    check_observation_budget(context.inputs, source, target, paths)
                check_fixed_preimage(
                    context.inputs.ignore_rules, paths, survey.live.evidence
                )
                metadata._publish(survey.observed, survey.live.resolve)
                metadata._publish(survey.stage.snapshot, survey.stage.resolve)
                live_evidence = _publish_observation(metadata, survey.observation)
                retained = _publish_observation(metadata, survey.stage_evidence)
                nonce = os.urandom(16)
                private = _private_stage(
                    metadata, safety_projection(metadata, context, number)
                )
                with _native_errors():
                    stage_key = private.build(nonce, target, paths, generation=number)
                stage_key = stage_key.in_scope(context.inputs.binding.keys[-1].scope)
                staged = survey_safety_stage(
                    metadata, context, number, nonce, stage_key, paths
                )
                staged_state, objects = stage_objects(paths)
                metadata._publish(staged_state, objects.get)
                staged_evidence = _publish_observation(metadata, staged.evidence)
                actions = _actions(
                    context.inputs,
                    paths,
                    survey.live_keys,
                    staged.keys,
                    stage_key,
                    generation=number,
                )
                prior_digest = stage_digest(survey.stage_evidence)
                intent = RecoveryIntent(
                    metadata.repository,
                    space,
                    context.operation.identity,
                    number,
                    context.prepared.staged.identity,
                    expected_serial,
                    survey.observation_digest,
                    safety,
                    safety,
                    tuple(
                        sorted(
                            (
                                *earlier,
                                prior_digest,
                                staged.digest,
                                *(stage.digest for stage in numbered),
                            )
                        )
                    ),
                    nonce,
                    RecoveryMode.RESTORE_SAFETY,
                    affected,
                    actions,
                )
                draft = RecoveryDraft(
                    intent,
                    live_evidence,
                    survey.stage.snapshot,
                    retained,
                    prior_digest,
                    survey.observed,
                    numbered,
                )
                plan = SafetyPlan(
                    draft, stage_key, staged_state, staged_evidence, staged.digest
                )

            verify_numbered_stages(metadata, context, numbered)
            with metadata._transaction("restore-safety-draft") as db:
                _equal(metadata, db, space, key, context)
                db.execute(
                    """INSERT INTO restore_recovery_intent(
                           operation,paused_serial,generation,plan,digest,observed,safety,
                           observation_digest,observation,stage_state,stage_digest,stage_evidence,
                           nonce,wire,mode,safety_stage) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)""",
                    (*_projection(draft), intent.identity.raw),
                )
                db.execute(
                    "INSERT INTO restore_safety_stage VALUES(?,?,?,?,?,?,?,?)",
                    _stage_row(plan),
                )
                _save_numbered_stages(db, draft)
            return plan

    def begin_recovery(
        self,
        space: WorkspaceId,
        *,
        key: bytes,
        expected_serial: int,
        confirmation: RecoveryConfirmation,
    ) -> RecoveryGeneration:
        _workspace_id(space)
        _key(key)
        _expected_serial(expected_serial)
        if type(confirmation) is not RecoveryConfirmation:
            raise TypeError("explicit RecoveryConfirmation required")
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            context = _lookup(metadata, db, space, key)
            draft = None if context is None else _draft(db, context, expected_serial)
        if draft is None or draft.intent.mode is not RecoveryMode.RESTORE_SAFETY:
            return super().begin_recovery(
                space,
                key=key,
                expected_serial=expected_serial,
                confirmation=confirmation,
            )
        return self._confirm_safety(space, key, expected_serial, confirmation)

    def _confirm_safety(
        self,
        space: WorkspaceId,
        key: bytes,
        serial: int,
        confirmation: RecoveryConfirmation,
    ) -> RecoveryGeneration:
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                draft = _draft(db, context, serial)
                if draft is None or _confirmation(draft) != confirmation:
                    raise StoreError(
                        "RequestMismatch",
                        "confirmation differs from the original Safety intent",
                    )
                plan = _read_plan(db, context, draft)
                existing = _generation(db, context, confirmation.generation)
                if existing is None:
                    _require_pause(db, context, serial)
                    number, pairs, earlier = _inputs(db, context)
            if existing is not None:
                if existing.confirmation != confirmation:
                    raise StoreError(
                        "Stale", "original pause has a different confirmed Recovery"
                    )
                self._seal_replay()
                return existing

            outcome = _event(
                context, OperationAction.RECOVER_SAFETY, OperationPhase.RECOVERY
            )
            _verify_safety(metadata, context, plan, number, pairs, earlier)
            with metadata._transaction("restore-recovery") as db:
                _equal(metadata, db, space, key, context)
                if _read_plan(db, context, draft) != plan:
                    raise StoreError("Stale", "Safety plan changed before confirmation")
                db.execute(
                    "INSERT INTO restore_recovery_generation VALUES(?,?,?,?,?,?,?)",
                    (
                        outcome.identity.raw,
                        confirmation.generation,
                        outcome.progress.serial,
                        serial,
                        confirmation.intent.raw,
                        confirmation.nonce,
                        confirmation.encode(metadata.repository, space),
                    ),
                )
                _append(db, outcome)
            return RecoveryGeneration(outcome, draft, confirmation)
