"""Check a proposal's exact private copies and future retention slots."""

from dataclasses import dataclass

from .attachment_control import NativeKey
from .attachment_reader import _AttachmentMetadata
from .attachment_writer import _native_errors
from .errors import Code, ContentError
from .identities import SnapshotId
from .object_files import StoreError
from .observation import RawPath
from .restore_applying_store import _Application, _confirmed_projection
from .restore_materialized_native import _members
from .restore_prepared_store import _private_stage
from .restore_stage import ActionPath, _slot, stage_snapshot
from .restore_staged_plan import StageInputs, _digest, _encode, _keys, _timestamp


@dataclass(frozen=True)
class SafetySurvey:
    snapshot: SnapshotId
    keys: dict[RawPath, NativeKey]
    evidence: bytes

    @property
    def digest(self) -> bytes:
        return safety_stage_digest(self.evidence)


def safety_stage_digest(evidence: bytes) -> bytes:
    return _digest(b"restore-safety-stage", b"v1", evidence)


def safety_projection(
    metadata: _AttachmentMetadata, context: _Application, number: int
) -> StageInputs:
    projection = _confirmed_projection(metadata, context) if number == 1 else None
    return context.inputs if projection is None else projection[0]


def safety_binding(
    metadata: _AttachmentMetadata, context: _Application, number: int, key: NativeKey
) -> tuple[StageInputs, NativeKey] | None:
    inputs = safety_projection(metadata, context, number)
    if inputs is context.inputs:
        return None
    return inputs, key.in_scope(inputs.binding.keys[-1].scope)


def survey_safety_stage(
    metadata: _AttachmentMetadata,
    context: _Application,
    generation: int,
    nonce: bytes,
    key: NativeKey,
    paths: tuple[ActionPath, ...],
    *,
    sync: bool = True,
    published: bool = False,
) -> SafetySurvey:
    inputs = safety_projection(metadata, context, generation)
    actual = key.in_scope(inputs.binding.keys[-1].scope)
    private = _private_stage(metadata, inputs)
    leaf = str(generation).encode("ascii") if published else private.candidate(nonce)
    members = {
        _slot(ordinal)
        for ordinal, action in enumerate(paths)
        if action.after is not None
    }
    with _native_errors():
        if private.locate(nonce, generation=generation) != leaf:
            raise StoreError(
                "RecoveryRequired", "Safety stage has unexpected placement"
            )
        with (
            private._owner() as owner,
            private._generation(owner, leaf, actual) as stage,
        ):
            _members(stage, members)
        first = private.survey(leaf, actual)
        if first.snapshot != stage_snapshot(paths):
            raise ContentError(
                Code.INTEGRITY, "staged Safety State differs from its action inventory"
            )
        if sync:
            private.sync(leaf, actual, first)
        last = private.survey(leaf, actual)
        if (
            first.snapshot,
            first.evidence.root,
            first.evidence.ancestry,
            first.evidence.entries,
        ) != (
            last.snapshot,
            last.evidence.root,
            last.evidence.ancestry,
            last.evidence.entries,
        ):
            raise StoreError(
                "RecoveryRequired", "safety proposal stage changed during verification"
            )
        with (
            private._owner() as owner,
            private._generation(owner, leaf, actual) as stage,
        ):
            _members(stage, members)
        if private.locate(nonce, generation=generation) != leaf:
            raise StoreError(
                "RecoveryRequired", "Safety stage placement changed during verification"
            )
    keys = {
        path: member.in_scope(key.scope)
        for path, member in _keys(last.evidence, actual).items()
    }
    evidence = _encode(
        [
            1,
            context.operation.identity.raw,
            generation,
            key.value(),
            last.snapshot.raw,
            [
                [
                    list(entry.path),
                    keys[entry.path].value(),
                    entry.stamp.mode,
                    entry.stamp.size,
                    _timestamp(entry.stamp.modified_ns),
                    _timestamp(entry.stamp.changed_ns),
                ]
                for entry in sorted(last.evidence.entries, key=lambda item: item.path)
            ],
        ]
    )
    return SafetySurvey(last.snapshot, keys, evidence)
