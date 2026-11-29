"""Independently verify the complete Safety result and retained originals."""

import stat
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from . import observation as obs
from .attachment_control import NativeKey
from .attachment_reader import _AttachmentMetadata
from .identities import SnapshotId
from .object_files import StoreError
from .restore_apply_control import AppliedPair, RestoreAction
from .restore_apply_native import MoveStage
from .restore_materialized_native import (
    MaterializationProblem,
    NativeMaterialization,
    _Retained,
    _Target,
)
from .restore_safety_action_native import (
    _Entry,
    _inventory,
    _live_inventory,
    _matches,
    _pinned_stage,
    _read_stage_inventory,
    _relocate,
)
from .restore_safety_store import SafetyPlan
from .restore_staged_plan import StageInputs


@dataclass(frozen=True)
class SafetyInventories:
    live: dict[obs.RawPath, _Entry]
    stage: dict[obs.RawPath, _Entry]


def acknowledged_inventories(
    metadata: _AttachmentMetadata,
    plan: SafetyPlan,
    observation: bytes,
    stage: bytes,
    history: Iterable[tuple[RestoreAction, AppliedPair, bytes]],
) -> SafetyInventories:
    live = _live_inventory(observation)
    retained = _pinned_stage(metadata, plan, stage)
    for action, pair, checkpoint in history:
        next_live = _live_inventory(pair.observation)
        next_stage = _read_stage_inventory(plan, action.ordinal, checkpoint)
        slot = (action.slot,)
        if not (
            _matches(
                next_live,
                _relocate(live, action.path, retained, slot),
                moved=action.path,
            )
            and _matches(
                next_stage, _relocate(retained, slot, live, action.path), moved=slot
            )
        ):
            raise StoreError(
                "InvalidStore", "Safety acknowledgment differs from the exact move"
            )
        live, retained = next_live, next_stage
    return SafetyInventories(live, retained)


class NativeSafetyMaterialization(NativeMaterialization):
    def __init__(
        self,
        metadata: _AttachmentMetadata,
        inputs: StageInputs,
        plan: SafetyPlan,
        observation: bytes,
        inventories: SafetyInventories,
        *,
        retained_only: bool = False,
        physical: tuple[StageInputs, NativeKey] | None = None,
    ) -> None:
        super().__init__(
            metadata,
            inputs,
            MoveStage(
                plan.stage, plan.intent.nonce, observation, plan.intent.generation
            ),
            retained_only=retained_only,
            physical=physical,
        )
        self.inventories = inventories

    @contextmanager
    def _target(
        self, target: SnapshotId, actions: tuple[RestoreAction, ...]
    ) -> Iterator[_Target]:
        with super()._target(target, actions) as sample:
            live = _inventory(
                sample.state,
                sample.observed.evidence,
                self._historical_keys(sample.keys),
            )
            if {path: entry.image for path, entry in live.items()} != {
                path: entry.image for path, entry in self.inventories.live.items()
            }:
                raise MaterializationProblem(
                    "target",
                    "complete Safety image differs from its acknowledged identities",
                )
            yield sample

    def _retained(self, actions: tuple[RestoreAction, ...], *, sync: bool) -> _Retained:
        retained = super()._retained(actions, sync=sync)
        actual = {
            (leaf, *path): (entry.key, stat.S_IMODE(entry.stamp.mode))
            for leaf, sample in retained.slots.items()
            for path, entry in sample.entries.items()
        }
        expected = {
            path: (entry.image.key.in_scope(self.staged.stage.scope), entry.permissions)
            for path, entry in self.inventories.stage.items()
        }
        if actual != expected:
            raise MaterializationProblem(
                "retention",
                "numbered originals differ from their acknowledged identities or permissions",
            )
        return retained
