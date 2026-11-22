"""Classify the first Safety action against both complete sealed inventories."""

import stat
from dataclasses import dataclass

from . import observation as obs
from .attachment_control import NativeKey, _array
from .attachment_reader import _AttachmentMetadata
from .object_files import StoreError
from .restore_apply_control import (
    NativeImage,
    PairClass,
    RestoreAction,
    decode_image,
    decode_path,
)
from .restore_apply_native import MoveStage, NativeApplication, _Survey
from .restore_materialized_native import _members
from .restore_safety_store import SafetyPlan
from .restore_stage import StageState, load_state
from .restore_staged_plan import StageInputs, _decode_control, _keys, _timestamp


@dataclass(frozen=True)
class _Entry:
    image: NativeImage
    modified: int | None
    changed: int | None


def _live_inventory(wire: bytes) -> dict[obs.RawPath, _Entry]:
    result = {}
    for raw in _array(_array(_decode_control(wire), 12)[11]):
        path, image, _, modified, changed = _array(raw, 5)
        result[decode_path(path)] = _Entry(
            decode_image(image), _stamp(modified), _stamp(changed)
        )
    return result


def _stamp(value: object) -> int | None:
    if value is None or type(value) is int:
        return value
    raise StoreError("InvalidStore", "invalid Safety inventory timestamp")


def _pinned_stage(
    metadata: _AttachmentMetadata, plan: SafetyPlan, wire: bytes
) -> dict[obs.RawPath, _Entry]:
    operation, generation, key, snapshot, entries = _array(_decode_control(wire), 6)[1:]
    if (
        operation != plan.intent.operation.raw
        or generation != plan.intent.generation
        or NativeKey.parse(key, kind=2) != plan.stage
        or snapshot != plan.staged_state.raw
    ):
        raise StoreError("InvalidStore", "Safety stage inventory has the wrong scope")
    state = load_state(plan.staged_state, metadata._files.read)
    result = {}
    for raw in _array(entries):
        path, native, _, _, modified, changed = _array(raw, 6)
        name = decode_path(path)
        item = state.entries.get(name)
        if item is None or name in result:
            raise StoreError(
                "InvalidStore", "Safety stage inventory has an unexpected path"
            )
        result[name] = _Entry(
            decode_image([native, item.mode, item.reference.raw]),
            _stamp(modified),
            _stamp(changed),
        )
    if result.keys() != state.entries.keys():
        raise StoreError("InvalidStore", "Safety stage inventory is incomplete")
    return result


def _inventory(
    state: StageState,
    evidence: obs.ObservationEvidence,
    keys: dict[obs.RawPath, NativeKey],
) -> dict[obs.RawPath, _Entry]:
    result = {}
    for item in evidence.entries:
        entry = state.entries[item.path]
        result[item.path] = _Entry(
            NativeImage(keys[item.path], entry.mode, entry.reference.raw),
            _timestamp(item.stamp.modified_ns),
            _timestamp(item.stamp.changed_ns),
        )
    return result


def _relocate(
    originals: dict[obs.RawPath, _Entry],
    path: obs.RawPath,
    replacements: dict[obs.RawPath, _Entry],
    source: obs.RawPath,
) -> dict[obs.RawPath, _Entry]:
    out = {
        name: entry for name, entry in originals.items() if name[: len(path)] != path
    }
    out.update(
        (path + name[len(source) :], entry)
        for name, entry in replacements.items()
        if name[: len(source)] == source
    )
    return out


def _matches(
    fresh: dict[obs.RawPath, _Entry],
    expected: dict[obs.RawPath, _Entry],
    *,
    moved: obs.RawPath = (),
) -> bool:
    if fresh.keys() != expected.keys():
        return False
    for path, item in fresh.items():
        old = expected[path]
        if moved and path == moved:
            if (item.image, item.modified) != (old.image, old.modified):
                return False
        elif moved and path == moved[: len(path)]:
            if (item.image.key, item.image.mode) != (old.image.key, old.image.mode):
                return False
        elif item != old:
            return False
    return True


class NativeSafetyAction(NativeApplication):
    def __init__(
        self,
        metadata: _AttachmentMetadata,
        inputs: StageInputs,
        plan: SafetyPlan,
        observation: bytes,
        stage_evidence: bytes,
    ) -> None:
        super().__init__(
            metadata,
            inputs,
            MoveStage(
                plan.stage, plan.intent.nonce, observation, plan.intent.generation
            ),
        )
        self.live_inventory = _live_inventory(observation)
        self.stage_inventory = _pinned_stage(metadata, plan, stage_evidence)
        self.staged_state = plan.staged_state

    def _classify(self, action: RestoreAction, survey: _Survey) -> PairClass:
        classification = super()._classify(action, survey)
        if classification is PairClass.UNVERIFIED:
            return classification
        live = _inventory(survey.state, survey.observation.evidence, survey.keys)
        with self.private.observe(self.numbered, self.staged.stage) as candidate:
            stage = _inventory(
                load_state(candidate.snapshot, candidate.resolve),
                candidate.evidence,
                _keys(candidate.evidence, self.staged.stage),
            )
        slot = (action.slot,)
        with (
            self.private._owner() as owner,
            self.private._generation(owner, self.numbered, self.staged.stage) as fd,
        ):
            _members(fd, {path[0] for path in stage})
        post = classification is PairClass.POST
        for entry in candidate.evidence.entries:
            mode = entry.stamp.mode
            if (
                (not post or entry.path[:1] != slot)
                and not stat.S_ISLNK(mode)
                and stat.S_IMODE(mode)
                != (0o700 if stat.S_ISDIR(mode) or mode & 0o111 else 0o600)
            ):
                return PairClass.UNVERIFIED
        if post:
            if not (
                _matches(
                    live,
                    _relocate(
                        self.live_inventory, action.path, self.stage_inventory, slot
                    ),
                    moved=action.path,
                )
                and _matches(
                    stage,
                    _relocate(
                        self.stage_inventory, slot, self.live_inventory, action.path
                    ),
                    moved=slot,
                )
            ):
                return PairClass.UNVERIFIED
        elif not (
            candidate.snapshot == self.staged_state
            and _matches(live, self.live_inventory)
            and _matches(stage, self.stage_inventory)
        ):
            return PairClass.UNVERIFIED
        return classification
