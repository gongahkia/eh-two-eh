"""Read the live tree and exact earlier stage while the paused owner is held."""

import os
from collections.abc import Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, replace

from . import _attachment_linux as native
from . import _observation_linux as linux
from . import codec
from . import observation as obs
from .attached_observation import observe_attached
from .attachment_control import NativeKey, _array
from .attachment_reader import _AttachmentMetadata
from .attachment_writer import _native_errors
from .errors import Code, ContentError
from .identities import SnapshotId
from .object_files import StoreError
from .restore_apply_native import NativeApplication, _fsync, _original_keys
from .restore_applying_store import _Application
from .restore_materialized_native import MaterializationProblem, _survey_errors
from .restore_prepared_store import _private_stage, _proof_scope
from .restore_stage import PrivateStage, load_state, surveyed
from .restore_staged_plan import (
    StagedRestore,
    StageInputs,
    _decode_control,
    _digest,
    _encode,
    _keys,
    _observation,
    _observation_entries,
    _timestamp,
    encode_observation,
)


@dataclass(frozen=True)
class RecoverySurvey:
    live: obs.ObservedDirectory
    stage: obs.ObservedDirectory
    observation: bytes
    stage_evidence: bytes
    live_keys: dict[obs.RawPath, NativeKey]

    @property
    def observed(self) -> SnapshotId:
        return self.live.snapshot

    @property
    def observation_digest(self) -> bytes:
        return _digest(b"observation", b"v2", self.observation)


def stage_digest(raw: bytes) -> bytes:
    return _digest(b"restore-recovery-stage", b"v1", raw)


def _sync_tree(
    native_app: NativeApplication, root: int, tree: obs.ObservedDirectory
) -> None:
    evidence = tree.evidence
    entries = {entry.path: entry for entry in evidence.entries}
    entries[()] = obs.ObservedEntry((), evidence.root, None, evidence.root_key)
    native_app._check_entries(root, b".", entries, sync=True)


def _matches(before: obs.ObservedDirectory, after: obs.ObservedDirectory) -> bool:
    left, right = before.evidence, after.evidence
    return (before.snapshot, left.root, left.ancestry, left.entries) == (
        after.snapshot,
        right.root,
        right.ancestry,
        right.entries,
    )


@contextmanager
def _stage_binding(
    private: PrivateStage, staged: StagedRestore
) -> Iterator[tuple[int, ...]]:
    if private.locate(staged.nonce) != b"0":
        raise StoreError("RecoveryRequired", "unverified earlier restore stage")
    with (
        obs._fd(os.open(b"/", linux.DIRECTORY)) as system,
        private._owner() as owner,
        private._generation(owner, b"0", staged.stage) as generation,
    ):
        if native._present(generation, b".git"):
            raise StoreError(
                "RecoveryRequired", "unverified entry in earlier restore stage"
            )
        yield system, owner, generation


def _observe_stage(
    private: PrivateStage, staged: StagedRestore
) -> AbstractContextManager[obs.ObservedDirectory | obs.ObservationRefused]:
    return obs._observe_bound(
        b"earlier restore stage",
        lambda: _stage_binding(private, staged),
        obs.DEFAULT_LIMITS,
        frozenset(),
        native_key=private._key,
    )


def _stage_evidence(context: _Application, stage: obs.ObservedDirectory) -> bytes:
    staged = context.prepared.staged
    stamp = stage.evidence.root
    state = load_state(stage.snapshot, stage.resolve)
    keys = _keys(stage.evidence, staged.stage)
    return _encode(
        [
            1,
            context.operation.identity.raw,
            0,
            staged.stage.value(),
            stage.snapshot.raw,
            [
                stamp.mode,
                stamp.links,
                _timestamp(stamp.modified_ns),
                _timestamp(stamp.changed_ns),
            ],
            _observation_entries(state, stage.evidence, keys),
        ]
    )


def stage_inventory(raw: bytes) -> list[codec.Value]:
    """Compare retained names, identities and bytes across separate surveys."""
    row = _array(_decode_control(raw), 7)
    stamp, entries = _array(row[5], 4), _array(row[6])
    return [*row[:5], stamp[:2], [_array(entry, 5)[:3] for entry in entries]]


def _physical_binding(
    metadata: _AttachmentMetadata, context: _Application, *, allow_rebind: bool
) -> tuple[StageInputs, StagedRestore]:
    inputs, stage = context.inputs, context.prepared.staged
    if not allow_rebind or stage.stage.boot == native.boot_id():
        return inputs, stage
    if not inputs.compact_observation or context.started is None:
        raise StoreError(
            "RecoveryRequired", "restore lacks cross-boot Recovery authority"
        )
    from .managed_rebind import _stable_restore_projection

    physical, key = _stable_restore_projection(metadata, context)
    return physical, replace(stage, stage=key)


def _proof_view(
    observed: obs.ObservedDirectory, physical: NativeKey, historical: NativeKey
) -> obs.ObservedDirectory:
    if physical == historical:
        return observed
    return replace(
        observed, evidence=_proof_scope(observed.evidence, physical, historical)
    )


def verify_recovery_retention(
    metadata: _AttachmentMetadata,
    context: _Application,
    expected: SnapshotId,
    historical: bytes,
    *,
    sync: bool = True,
    allow_rebind: bool = False,
) -> bytes:
    """Resample the exact earlier stage under the Recovery owner."""
    inputs, staged = _physical_binding(metadata, context, allow_rebind=allow_rebind)
    original = context.prepared.staged.stage
    inventory = stage_inventory(historical)
    with _survey_errors("retention"):
        native_app = NativeApplication(metadata, inputs, staged, retained_only=True)
        private = native_app.private
        with _observe_stage(private, staged) as result:
            stage = surveyed(result)
            fresh = _stage_evidence(context, _proof_view(stage, staged.stage, original))
            if stage.snapshot != expected or stage_inventory(fresh) != inventory:
                raise MaterializationProblem(
                    "retention", "earlier stage differs from the confirmed inventory"
                )
            if sync:
                with _stage_binding(private, staged) as chain:
                    _sync_tree(native_app, chain[-1], stage)
                    _fsync(chain[-2])
                metadata._event("restore-keep-retention-synced")
            with _observe_stage(private, staged) as again:
                if not _matches(stage, surveyed(again)):
                    raise MaterializationProblem(
                        "retention", "earlier restore stage changed after sync"
                    )
    return fresh


@contextmanager
def survey_recovery(
    metadata: _AttachmentMetadata,
    context: _Application,
    *,
    sync: bool = False,
    numbered_keys: frozenset[NativeKey] = frozenset(),
    pending_originals: frozenset[NativeKey] = frozenset(),
    allow_rebind: bool = False,
) -> Iterator[RecoverySurvey]:
    inputs, staged = _physical_binding(metadata, context, allow_rebind=allow_rebind)
    original = context.prepared.staged
    private = _private_stage(metadata, inputs)
    attachment = inputs.attachment
    original_attachment = context.inputs.attachment
    assert attachment.seal is not None
    assert original_attachment.seal is not None

    with (
        _native_errors(),
        _observe_stage(private, staged) as staged_result,
        observe_attached(
            attachment.claim,
            attachment.seal,
            limits=context.inputs.limits,
            include_native_keys=True,
            protected=metadata._protected_directories(),
            fixed_rules=context.inputs.ignore_rules,
        ) as live_result,
        ExitStack() as fresh_live_lifetime,
    ):
        stage = surveyed(staged_result)
        live = surveyed(live_result)
        live_state = load_state(
            live.snapshot, live.resolve, limits=context.inputs.limits
        )
        stage_proof = _proof_view(stage, staged.stage, original.stage)
        live_proof = _proof_view(
            live, attachment.seal.root, original_attachment.seal.root
        )
        stage_keys = _keys(stage_proof.evidence, original.stage)
        live_keys = _keys(live_proof.evidence, original_attachment.seal.root)
        displaced = {
            action.path
            for ordinal in range(context.total)
            if (action := context.action(ordinal)).before is not None
        }
        accounted_for = {*live_keys.values(), *stage_keys.values(), *numbered_keys}
        if not pending_originals <= accounted_for:
            raise StoreError(
                "RecoveryRequired", "unlocated original from an interrupted Safety move"
            )
        for path, key in _original_keys(staged.observation).items():
            if key not in accounted_for and any(
                path[:length] in displaced for length in range(1, len(path) + 1)
            ):
                raise StoreError(
                    "RecoveryRequired", f"unlocated displaced original at {path!r}"
                )
        stage_evidence = _stage_evidence(context, stage_proof)
        if sync:
            native_app = NativeApplication(metadata, inputs, staged, retained_only=True)
            with _survey_errors("target"), native_app.binding() as chain:
                _sync_tree(native_app, chain[-1], live)
            with _survey_errors("retention"), _stage_binding(private, staged) as chain:
                _sync_tree(native_app, chain[-1], stage)
                _fsync(chain[-2])
            metadata._event("restore-keep-current-synced")
            with _survey_errors("target"):
                after = surveyed(
                    fresh_live_lifetime.enter_context(
                        observe_attached(
                            attachment.claim,
                            attachment.seal,
                            limits=context.inputs.limits,
                            include_native_keys=True,
                            protected=metadata._protected_directories(),
                            fixed_rules=context.inputs.ignore_rules,
                        )
                    )
                )
                if not _matches(live, after):
                    raise MaterializationProblem(
                        "target", "live Recovery State changed after sync"
                    )
                live = after
        with _observe_stage(private, staged) as rechecked:
            current = surveyed(rechecked)
            if not _matches(stage, current):
                if sync:
                    raise MaterializationProblem(
                        "retention", "earlier restore stage changed after sync"
                    )
                raise ContentError(
                    Code.INTEGRITY, "earlier restore stage changed during survey"
                )
        yield RecoverySurvey(
            live,
            stage,
            encode_observation(
                context.inputs,
                _observation(context.inputs, live_state, live_proof, live_keys),
            ),
            stage_evidence,
            live_keys,
        )
