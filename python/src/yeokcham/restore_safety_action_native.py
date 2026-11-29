"""Classify a Safety action against both complete sealed inventories."""

import stat
from collections.abc import Callable
from dataclasses import dataclass

from . import codec
from . import observation as obs
from .attachment_control import NativeKey, _array
from .attachment_reader import _AttachmentMetadata
from .object_files import StoreError
from .restore_apply_control import (
    AppliedPair,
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
from .restore_staged_plan import (
    StageInputs,
    _decode_control,
    _digest,
    _encode,
    _keys,
    _timestamp,
    decode_observation,
)


@dataclass(frozen=True)
class _Entry:
    image: NativeImage
    modified: int | None
    changed: int | None
    permissions: int | None = None


def _live_inventory(wire: bytes) -> dict[obs.RawPath, _Entry]:
    result = {}
    for raw in _array(decode_observation(wire)[11]):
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
        path, native, mode, _, modified, changed = _array(raw, 6)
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
            _permissions(mode),
        )
    if result.keys() != state.entries.keys():
        raise StoreError("InvalidStore", "Safety stage inventory is incomplete")
    return result


def _inventory(
    state: StageState,
    evidence: obs.ObservationEvidence,
    keys: dict[obs.RawPath, NativeKey],
    *,
    stage: bool = False,
) -> dict[obs.RawPath, _Entry]:
    result = {}
    for item in evidence.entries:
        entry = state.entries[item.path]
        result[item.path] = _Entry(
            NativeImage(keys[item.path], entry.mode, entry.reference.raw),
            _timestamp(item.stamp.modified_ns),
            _timestamp(item.stamp.changed_ns),
            stat.S_IMODE(item.stamp.mode) if stage else None,
        )
    return result


def _permissions(value: codec.Value) -> int:
    if type(value) is not int:
        raise StoreError("InvalidStore", "invalid Safety inventory permissions")
    return stat.S_IMODE(value)


def _stage_scope(plan: SafetyPlan, ordinal: int) -> list[codec.Value]:
    return [
        1,
        plan.intent.operation.raw,
        plan.intent.generation,
        ordinal,
        plan.stage.value(),
    ]


def _read_stage_inventory(
    plan: SafetyPlan, ordinal: int, wire: bytes
) -> dict[obs.RawPath, _Entry]:
    row = _array(_decode_control(wire), 6)
    if row[:5] != _stage_scope(plan, ordinal):
        raise StoreError(
            "InvalidStore", "Safety post-pair stage inventory has the wrong scope"
        )
    result = {}
    for item in _array(row[-1]):
        path, image, modified, changed, mode = _array(item, 5)
        name = decode_path(path)
        if name in result:
            raise StoreError(
                "InvalidStore", "Safety post-pair stage inventory repeats a path"
            )
        result[name] = _Entry(
            decode_image(image), _stamp(modified), _stamp(changed), _permissions(mode)
        )
    return result


def safety_pair_stage_digest(wire: bytes) -> bytes:
    return _digest(b"restore-safety-pair-stage", b"v1", wire)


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
        if (
            item.permissions is not None
            and old.permissions is not None
            and item.permissions != old.permissions
        ):
            return False
        if moved and path == moved:
            if (item.image, item.modified) != (old.image, old.modified):
                return False
        elif moved and path == moved[: len(path)]:
            if (item.image.key, item.image.mode) != (old.image.key, old.image.mode):
                return False
        elif (item.image, item.modified, item.changed) != (
            old.image,
            old.modified,
            old.changed,
        ):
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
        *,
        previous: tuple[AppliedPair, bytes] | None = None,
        check_retained: Callable[[], None] | None = None,
        physical: tuple[StageInputs, NativeKey] | None = None,
    ) -> None:
        super().__init__(
            metadata,
            inputs,
            MoveStage(
                plan.stage, plan.intent.nonce, observation, plan.intent.generation
            ),
            physical=physical,
        )
        self.live_inventory = _live_inventory(observation)
        self.stage_inventory = _pinned_stage(metadata, plan, stage_evidence)
        if previous is not None:
            pair, stage = previous
            self.live_inventory = _live_inventory(pair.observation)
            self.stage_inventory = _read_stage_inventory(plan, pair.ordinal, stage)
        self.plan = plan
        self._check_retained = check_retained
        self._record_stage = False
        self._post_stage: bytes | None = None

    def advance_with_stage(
        self, action: RestoreAction, serial: int
    ) -> tuple[AppliedPair, bytes]:
        self._record_stage = True
        self._post_stage = None
        pair = self.advance(action, serial)
        if self._post_stage is None:
            raise StoreError(
                "InvalidStore", "Safety post-pair lacks its stage inventory"
            )
        return pair, self._post_stage

    def _rename(self, action: RestoreAction, live: int, stage: int) -> None:
        if self._check_retained is not None:
            self._check_retained()
        if action.ordinal or self._check_retained is not None:
            # Recheck the current inventory after syncing or surveying older stages.
            with self._survey(action) as pre:
                if self._classify(action, pre) is not PairClass.PRE:
                    raise StoreError(
                        "RecoveryRequired",
                        "Safety inventory changed before the next move",
                    )
        super()._rename(action, live, stage)

    def _classify(self, action: RestoreAction, survey: _Survey) -> PairClass:
        classification = super()._classify(action, survey)
        if classification is PairClass.UNVERIFIED:
            return classification
        live = _inventory(
            survey.state,
            survey.observation.evidence,
            self._historical_keys(survey.keys),
        )
        with self.private.observe(self.numbered, self.staged.stage) as candidate:
            stage = _inventory(
                load_state(candidate.snapshot, candidate.resolve),
                candidate.evidence,
                self._historical_keys(_keys(candidate.evidence, self.staged.stage)),
                stage=True,
            )
        slot = (action.slot,)
        with (
            self.private._owner() as owner,
            self.private._generation(owner, self.numbered, self.staged.stage) as fd,
        ):
            _members(fd, {path[0] for path in stage})
        post = classification is PairClass.POST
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
            if self._record_stage:
                self._post_stage = _encode(
                    [
                        *_stage_scope(self.plan, action.ordinal),
                        [
                            [
                                list(path),
                                entry.image.value(),
                                entry.modified,
                                entry.changed,
                                entry.permissions,
                            ]
                            for path, entry in sorted(stage.items())
                        ],
                    ]
                )
        elif not (
            _matches(live, self.live_inventory)
            and _matches(stage, self.stage_inventory)
        ):
            return PairClass.UNVERIFIED
        return classification
