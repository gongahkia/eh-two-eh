"""Fresh native survey of the full target and all reserved retained slots."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from . import _observation_linux as linux
from . import observation as obs
from .attached_observation import observe_attached
from .attachment_control import NativeKey
from .attachment_writer import _native_errors
from .errors import ContentError
from .identities import SnapshotId
from .object_files import StoreError
from .restore_apply_control import NativeImage, RestoreAction
from .restore_apply_native import (
    ApplySyncError,
    NativeApplication,
    _at_path,
    _fsync,
    _private_modes,
    _Sample,
)
from .restore_stage import StageState, load_state, surveyed
from .restore_staged_plan import _keys, _observation, encode_observation


class MaterializationProblem(StoreError):
    def __init__(self, side: str, message: str):
        super().__init__("RecoveryRequired", f"{side}: {message}")
        self.side = side


@contextmanager
def _survey_errors(side: str) -> Iterator[None]:
    try:
        with _native_errors():
            yield
    except (ApplySyncError, MaterializationProblem):
        raise
    except StoreError as error:
        if error.code in ("InvalidStore", "IdentityMismatch", "UncertainCommit"):
            raise
        raise MaterializationProblem(side, str(error)) from error
    except ContentError as error:
        raise MaterializationProblem(side, str(error)) from error


@dataclass(frozen=True)
class _Target:
    observed: obs.ObservedDirectory
    state: StageState
    keys: dict[obs.RawPath, NativeKey]


@dataclass(frozen=True)
class _Retained:
    root: obs.NativeStamp
    slots: dict[bytes, _Sample]


def _members(fd: int, expected: set[bytes]) -> None:
    remaining = set(expected)
    with (
        obs._fd(linux.open_at(fd, b".", linux.DIRECTORY)) as fresh,
        os.scandir(fresh) as listing,
    ):
        for entry in listing:
            name = os.fsencode(entry.name)
            if name not in remaining:
                raise MaterializationProblem(
                    "retention", f"unexpected retained slot {name!r}"
                )
            remaining.remove(name)
    if remaining:
        raise MaterializationProblem(
            "retention", f"missing retained slot {min(remaining)!r}"
        )


class NativeMaterialization(NativeApplication):
    @contextmanager
    def _target(
        self,
        target: SnapshotId,
        actions: tuple[RestoreAction, ...],
    ) -> Iterator[_Target]:
        claim, seal = self.inputs.attachment.claim, self.inputs.attachment.seal
        assert seal is not None
        with (
            _survey_errors("target"),
            observe_attached(
                claim,
                seal,
                limits=self.inputs.limits,
                protected=self.protected,
                include_native_keys=True,
                fixed_rules=self.inputs.ignore_rules,
            ) as result,
        ):
            observed = surveyed(result)
            if observed.snapshot != target:
                raise MaterializationProblem(
                    "target", "whole attached State differs from the target"
                )
            state = load_state(
                observed.snapshot, observed.resolve, limits=self.inputs.limits
            )
            keys = _keys(observed.evidence, seal.root)
            for action in actions:
                self._check_postimage(action, observed.evidence, state, keys)
            sample = _Target(observed, state, keys)
            # retain the detached spool while the caller compares the surveys
            yield sample

    def _check_postimage(
        self,
        action: RestoreAction,
        observed: obs.ObservationEvidence,
        state: StageState,
        keys: dict[obs.RawPath, NativeKey],
    ) -> None:
        path = action.path
        if keys.get(path[:-1]) != action.parent or any(
            keys.get(path[:depth]) != self.originals.get(path[:depth])
            for depth in range(1, len(path))
        ):
            raise MaterializationProblem(
                "target", f"postimage ancestry changed at {path!r}"
            )
        entry = state.entries.get(path)
        image = (
            None
            if entry is None
            else NativeImage(keys[path], entry.mode, entry.reference.raw)
        )
        if image != action.after:
            raise MaterializationProblem(
                "target", f"postimage identity changed at {path!r}"
            )
        if image is not None and not _private_modes(
            _Sample(image, _at_path(observed.entries, path))
        ):
            raise MaterializationProblem(
                "target", f"postimage permissions changed at {path!r}"
            )

    def _sync_target(self, target: _Target) -> None:
        evidence = target.observed.evidence
        entries = {entry.path: entry for entry in evidence.entries}
        entries[()] = obs.ObservedEntry((), evidence.root, None, target.keys[()])
        with _survey_errors("target"), self.binding() as chain:
            self._check_entries(chain[-1], b".", entries, sync=True)

    @contextmanager
    def _generation(self) -> Iterator[tuple[int, int, int]]:
        if (
            self.private.locate(self.staged.nonce, generation=self.staged.generation)
            != self.numbered
        ):
            raise MaterializationProblem("retention", "ambiguous restore generation")
        with (
            obs._fd(os.open(b"/", linux.DIRECTORY)) as system,
            self.private._owner() as owner,
            self.private._generation(
                owner, self.numbered, self.staged.stage
            ) as generation,
        ):
            yield system, owner, generation

    def _retained(self, actions: tuple[RestoreAction, ...], *, sync: bool) -> _Retained:
        displaced = {
            action.slot: action for action in actions if action.before is not None
        }
        with (
            _survey_errors("retention"),
            self._generation() as (system, owner, generation),
        ):
            root = obs._stamp(os.fstat(generation))
            _members(generation, set(displaced))
            slots = {}
            for leaf, action in displaced.items():
                sample = self._sample_slot(system, generation, leaf)
                if (
                    sample is None
                    or sample.image != action.before
                    or not self._original(action, sample)
                ):
                    raise MaterializationProblem(
                        "retention", f"retained original differs at {leaf!r}"
                    )
                self._check_tree(generation, leaf, sample, sync=sync)
                slots[leaf] = sample
            obs._same(obs._stamp(os.fstat(generation)), root, ())
            if sync:
                _fsync(generation)
                _fsync(owner)
            return _Retained(root, slots)

    def _recheck_retained(self, retained: _Retained) -> None:
        with _survey_errors("retention"), self._generation() as (_, _, generation):
            obs._same(obs._stamp(os.fstat(generation)), retained.root, ())
            _members(generation, set(retained.slots))
            for leaf, sample in retained.slots.items():
                self._check_tree(generation, leaf, sample)
            obs._same(obs._stamp(os.fstat(generation)), retained.root, ())

    def verify_retention(self, actions: tuple[RestoreAction, ...]) -> None:
        retained = self._retained(actions, sync=True)
        self.metadata._event("restore-retention-synced")
        self._recheck_retained(retained)

    def verify(
        self,
        target: SnapshotId,
        actions: tuple[RestoreAction, ...],
        *,
        sync: bool,
    ) -> bytes:
        with self._target(target, actions) as before:
            if sync:
                self._sync_target(before)
            retained = self._retained(actions, sync=sync)
            if sync:
                self.metadata._event("restore-materialized-synced")
            with self._target(target, actions) as fresh:
                first, last = before.observed.evidence, fresh.observed.evidence
                if (first.root, first.ancestry, first.entries) != (
                    last.root,
                    last.ancestry,
                    last.entries,
                ):
                    raise MaterializationProblem(
                        "target", "whole target changed during retained survey"
                    )
                self._recheck_retained(retained)
                return encode_observation(
                    self.inputs,
                    _observation(self.inputs, fresh.state, fresh.observed, fresh.keys),
                )
