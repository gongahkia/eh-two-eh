"""Bounded native moves and independent proof of both physical sides."""

import os
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace

from . import _observation_linux as linux
from . import content
from . import observation as obs
from .attached_observation import _attachment_binding, observe_attached
from .attachment_control import NativeKey, _array
from .attachment_reader import _AttachmentMetadata
from .attachment_writer import _RENAME_NOREPLACE, _native_errors
from .errors import Code, ContentError
from .object_files import StoreError
from .restore_apply_control import (
    ActionKind,
    AppliedPair,
    NativeImage,
    PairClass,
    RestoreAction,
    decode_image,
    decode_path,
    post_pair,
)
from .restore_ignore import check_rule_visibility, retained_rules
from .restore_prepared_store import _private, _private_stage
from .restore_stage import StageState, load_state, surveyed
from .restore_staged_plan import (
    StagedRestore,
    StageInputs,
    _keys,
    _observation,
    decode_observation,
    encode_observation,
)

_RENAME_EXCHANGE = 2


class ApplySyncError(StoreError):
    def __init__(self, error: OSError):
        super().__init__("RecoveryRequired", f"restore sync failed: {error}")


def _fsync(fd: int) -> None:
    try:
        os.fsync(fd)
    except OSError as error:
        raise ApplySyncError(error) from error


def _check_restore_rules(
    directory: int,
    expected: bytes | None,
    *,
    fixed: bool = False,
    alternate: bytes | None = None,
) -> None:
    name = obs._IGNORE
    try:
        pin = linux.open_at(directory, name, linux.PIN)
    except FileNotFoundError:
        if expected is not None:
            raise StoreError(
                "RecoveryRequired", "retained restore rules disappeared"
            ) from None
        return
    with obs._fd(pin):
        stamp = obs._stamp(os.fstat(pin))
        if not stat.S_ISREG(stamp.mode) or stamp.links != 1 or stamp.size > 65536:
            raise StoreError("RecoveryRequired", "restore ignore file is unsupported")
        with obs._fd(linux.open_at(directory, name, linux.REGULAR)) as fd:
            obs._same(obs._stamp(os.fstat(fd)), stamp, (name,))
            data = b"".join(obs._feeds(fd, stamp.size, (name,)))
            obs._same(obs._stamp(os.fstat(fd)), stamp, (name,))
        with obs._fd(linux.open_at(directory, name, linux.PIN)) as member:
            obs._same(obs._stamp(os.fstat(member)), stamp, (name,))
        if fixed and data not in (expected, alternate):
            raise StoreError("RecoveryRequired", "retained restore rules changed")
        if not fixed and not obs._inert_ignore(data):
            raise StoreError(
                "RecoveryRequired", "active ignore rule before restore move"
            )


@dataclass(frozen=True)
class _Sample:
    image: NativeImage
    entries: dict[obs.RawPath, obs.ObservedEntry]


@dataclass(frozen=True)
class _Survey:
    live: _Sample | None
    slot: _Sample | None
    observation: obs.ObservedDirectory
    state: StageState
    keys: dict[obs.RawPath, NativeKey]


def _at_path(
    entries: tuple[obs.ObservedEntry, ...], path: obs.RawPath
) -> dict[obs.RawPath, obs.ObservedEntry]:
    length = len(path)
    return {
        entry.path[length:]: entry for entry in entries if entry.path[:length] == path
    }


def _image(sample: _Sample | None) -> NativeImage | None:
    return None if sample is None else sample.image


def _private_modes(sample: _Sample | None) -> bool:
    if sample is None:
        return True
    for entry in sample.entries.values():
        mode = entry.stamp.mode
        if not stat.S_ISLNK(mode) and stat.S_IMODE(mode) != (
            0o700 if stat.S_ISDIR(mode) or mode & 0o111 else 0o600
        ):
            return False
    return True


def _original_keys(observation: bytes) -> dict[obs.RawPath, NativeKey]:
    old = decode_observation(observation)
    originals = {}
    for raw in _array(old[11]):
        path, image, _, _, _ = _array(raw, 5)
        originals[decode_path(path)] = decode_image(image).key
    return originals


@dataclass(frozen=True)
class MoveStage:
    stage: NativeKey
    nonce: bytes
    observation: bytes
    generation: int


class NativeApplication:
    def __init__(
        self,
        metadata: _AttachmentMetadata,
        inputs: StageInputs,
        staged: StagedRestore | MoveStage,
        *,
        retained_only: bool = False,
        physical: tuple[StageInputs, NativeKey] | None = None,
    ):
        self.metadata = metadata
        self.historical = inputs
        if physical is not None:
            inputs, physical_stage = physical
            staged = replace(staged, stage=physical_stage)
        self.inputs = inputs
        self.staged = (
            MoveStage(staged.stage, staged.nonce, staged.observation, 0)
            if isinstance(staged, StagedRestore)
            else staged
        )
        self.numbered = str(self.staged.generation).encode("ascii")
        self.private = (
            _private_stage(metadata, inputs)
            if retained_only
            else _private(metadata, inputs)
        )
        self.protected = metadata._protected_directories()
        claim, seal = inputs.attachment.claim, inputs.attachment.seal
        assert seal is not None
        self.root = b"/home/" + b"/".join((*claim.parent.components, claim.leaf))
        self.binding = _attachment_binding(claim, seal, self.root, self.protected)
        self.originals = _original_keys(staged.observation)
        if physical is not None:
            self.originals = {
                path: key.in_scope(physical_stage.scope)
                for path, key in self.originals.items()
            }

    def _physical_action(self, action: RestoreAction) -> RestoreAction:
        if self.inputs is self.historical:
            return action
        scope = self.staged.stage.scope

        def project(image: NativeImage | None) -> NativeImage | None:
            return (
                None if image is None else replace(image, key=image.key.in_scope(scope))
            )

        return replace(
            action,
            parent=action.parent.in_scope(scope),
            before=project(action.before),
            after=project(action.after),
        )

    def _proof(
        self,
        state: StageState,
        observed: obs.ObservedDirectory,
        keys: dict[obs.RawPath, NativeKey],
    ) -> bytes:
        return encode_observation(
            self.historical,
            _observation(self.historical, state, observed, self._historical_keys(keys)),
        )

    def _historical_keys(
        self, keys: dict[obs.RawPath, NativeKey]
    ) -> dict[obs.RawPath, NativeKey]:
        if self.inputs is self.historical:
            return keys
        scope = self.historical.binding.keys[-1].scope
        return {path: key.in_scope(scope) for path, key in keys.items()}

    @contextmanager
    def _descriptors(
        self, action: RestoreAction, keys: dict[obs.RawPath, NativeKey]
    ) -> Iterator[tuple[int, int, int, tuple[int, ...]]]:
        with (
            ExitStack() as stack,
            self.binding() as chain,
            self.private._owner() as owner,
            self.private._generation(
                owner, self.numbered, self.staged.stage
            ) as generation,
        ):
            parent = chain[-1]
            ancestors = [parent]
            if self.private._key(parent) != keys[()]:
                raise StoreError("RecoveryRequired", "live restore root changed")
            for index, name in enumerate(action.path[:-1], 1):
                parent = stack.enter_context(
                    obs._fd(linux.open_at(parent, name, linux.DIRECTORY))
                )
                prefix = action.path[:index]
                key = self.private._key(parent)
                if key != keys.get(prefix) or key != self.originals.get(prefix):
                    raise StoreError(
                        "RecoveryRequired", "live restore ancestry changed"
                    )
                ancestors.append(parent)
            if self.private._key(parent) != action.parent:
                raise StoreError("RecoveryRequired", "live action parent changed")
            if (
                self.private.locate(
                    self.staged.nonce, generation=self.staged.generation
                )
                != self.numbered
            ):
                raise StoreError("RecoveryRequired", "ambiguous restore generation")
            yield chain[0], parent, generation, tuple(ancestors)

    def _sample_slot(self, system: int, parent: int, leaf: bytes) -> _Sample | None:
        # the private ordinal is a single leaf, including a verified absence
        if not self._present(parent, leaf):
            return None
        with obs._spool(system, obs.DEFAULT_LIMITS) as spool:
            scan = obs._Scan(
                spool,
                os.fstat(parent).st_dev,
                self.protected,
                native_key=self.private._key,
            )
            root = (leaf,)
            row = scan._entry(parent, leaf, root, False)
            scan._entry(parent, leaf, root, True)
            assert row is not None
            mode, reference = (
                (3, row.tree.raw)
                if isinstance(row, content.Directory)
                else (int(row.mode), row.content.raw)
            )
            entry = scan.evidence[root]
            assert entry.key is not None
            sample = _Sample(
                NativeImage(entry.key, mode, reference),
                _at_path(tuple(scan.evidence.values()), root),
            )
            if any(
                item.key is None or (item.key.kind != 2 and item.stamp.links != 1)
                for item in sample.entries.values()
            ):
                raise StoreError("RecoveryRequired", "aliased private restore entry")
            return sample

    @staticmethod
    def _present(parent: int, leaf: bytes) -> bool:
        try:
            with obs._fd(linux.open_at(parent, leaf, linux.PIN)):
                return True
        except FileNotFoundError:
            return False

    @contextmanager
    def _survey(self, action: RestoreAction) -> Iterator[_Survey]:
        claim, seal = self.inputs.attachment.claim, self.inputs.attachment.seal
        assert seal is not None
        with observe_attached(
            claim,
            seal,
            limits=self.inputs.limits,
            protected=self.protected,
            include_native_keys=True,
            fixed_rules=self.inputs.ignore_rules,
            alternate_rules=self.inputs.before_rules,
        ) as result:
            observed = surveyed(result)
            if self.inputs.before_rules is not None:
                check_rule_visibility(
                    self.inputs.before_rules,
                    self.inputs.ignore_rules,
                    observed.evidence,
                    hidden=self.inputs.hidden_on_restore,
                    revealed=self.inputs.revealed_on_restore,
                )
            state = load_state(
                observed.snapshot, observed.resolve, limits=self.inputs.limits
            )
            keys = _keys(observed.evidence, seal.root)
            row = state.entries.get(action.path)
            live = (
                None
                if row is None
                else _Sample(
                    NativeImage(keys[action.path], row.mode, row.reference.raw),
                    _at_path(observed.evidence.entries, action.path),
                )
            )
            with self._descriptors(action, keys) as (system, parent, stage, _):
                self._check_tree(parent, action.path[-1], live)
                slot = self._sample_slot(system, stage, action.slot)
                self._check_tree(stage, action.slot, slot)
            yield _Survey(live, slot, observed, state, keys)

    def _original(self, action: RestoreAction, sample: _Sample | None) -> bool:
        if action.before is None:
            return sample is None
        if sample is None:
            return False
        size = len(action.path)
        return {
            path[size:]: key
            for path, key in self.originals.items()
            if path[:size] == action.path
        } == {path: entry.key for path, entry in sample.entries.items()}

    def _classify(self, action: RestoreAction, survey: _Survey) -> PairClass:
        live, slot = _image(survey.live), _image(survey.slot)
        if (
            (live, slot) == (action.before, action.after)
            and self._original(action, survey.live)
            and _private_modes(survey.slot)
        ):
            return PairClass.PRE
        if (
            (live, slot) == (action.after, action.before)
            and self._original(action, survey.slot)
            and _private_modes(survey.live)
        ):
            return PairClass.POST
        return PairClass.UNVERIFIED

    def _check_tree(
        self, parent: int, name: bytes, sample: _Sample | None, *, sync: bool = False
    ) -> None:
        if sample is None:
            if self._present(parent, name):
                raise StoreError(
                    "RecoveryRequired", "expected empty restore name is occupied"
                )
            return
        self._check_entries(
            parent,
            name,
            sample.entries,
            sync=sync,
            complete=self.inputs.ignore_rules is not None,
        )

    def _check_entries(
        self,
        parent: int,
        name: bytes,
        entries: dict[obs.RawPath, obs.ObservedEntry],
        *,
        sync: bool = False,
        complete: bool = False,
    ) -> None:
        children: dict[obs.RawPath, list[obs.RawPath]] = {}
        for path in entries:
            if path:
                children.setdefault(path[:-1], []).append(path)

        def verify(at: int, leaf: bytes, path: obs.RawPath) -> None:
            entry = entries[path]
            mode = entry.stamp.mode
            flags = (
                linux.DIRECTORY
                if stat.S_ISDIR(mode)
                else (linux.REGULAR if stat.S_ISREG(mode) and sync else linux.PIN)
            )
            with obs._fd(linux.open_at(at, leaf, flags)) as fd:
                obs._same(obs._stamp(os.fstat(fd)), entry.stamp, entry.path)
                if self.private._key(fd) != entry.key:
                    raise StoreError(
                        "RecoveryRequired", "restore member identity changed"
                    )
                if complete and stat.S_ISDIR(mode):
                    expected = {child[-1] for child in children.get(path, ())}
                    with os.scandir(fd) as listed:
                        for item in listed:
                            name = os.fsencode(item.name)
                            if name not in expected:
                                raise StoreError(
                                    "RecoveryRequired",
                                    "restore directory contains unobserved native entries",
                                )
                            expected.remove(name)
                    if expected:
                        raise StoreError(
                            "RecoveryRequired", "restore directory member disappeared"
                        )
                for child in children.get(path, ()):
                    verify(fd, child[-1], child)
                if sync and not stat.S_ISLNK(mode):
                    _fsync(fd)
                obs._same(obs._stamp(os.fstat(fd)), entry.stamp, entry.path)
                with obs._fd(linux.open_at(at, leaf, linux.PIN)) as member:
                    obs._same(obs._stamp(os.fstat(member)), entry.stamp, entry.path)

        verify(parent, name, ())

    def classify(self, action: RestoreAction) -> PairClass:
        action = self._physical_action(action)
        with _native_errors(), self._survey(action) as survey:
            return self._classify(action, survey)

    def _rename(self, action: RestoreAction, live: int, stage: int) -> None:
        name = action.path[-1]
        if action.kind is ActionKind.RETAIN:
            source, source_name, dest, dest_name = live, name, stage, action.slot
        else:
            source, source_name, dest, dest_name = stage, action.slot, live, name
        flags = (
            _RENAME_EXCHANGE
            if action.kind is ActionKind.EXCHANGE
            else _RENAME_NOREPLACE
        )
        linux._checked(
            linux._LIBC.renameat2(source, source_name, dest, dest_name, flags)
        )

    def _check_late_ignore_scope(
        self,
        action: RestoreAction,
        live: int,
        stage: int,
        ancestors: tuple[int, ...],
        pre: _Survey,
    ) -> None:
        rules = self.inputs.ignore_rules
        prior = self.inputs.before_rules
        base = action.path[:-1]
        for depth, directory in enumerate(ancestors):
            _check_restore_rules(
                directory,
                None if rules is None else rules.get(action.path[:depth]),
                fixed=rules is not None,
                alternate=None if prior is None else prior.get(action.path[:depth]),
            )
        # A new member or changed rule inside a moved directory invalidates
        # its sampled inventory. Check both images again at the rename edge.
        for parent, name, sample in (
            (live, action.path[-1], pre.live),
            (stage, action.slot, pre.slot),
        ):
            if self.inputs.ignore_rules is not None or action.path[-1] == obs._IGNORE:
                self._check_tree(parent, name, sample)
                continue
            try:
                mode = os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(mode):
                self._check_tree(parent, name, sample)

        if (
            action.path[-1] == obs._IGNORE
            and rules is not None
            and prior is not None
            and rules[base] != prior[base]
        ):
            observed = pre.observation
            actual = retained_rules(
                observed.snapshot, observed.resolve, include_inert=True
            )
            assert actual is not None
            check_rule_visibility(
                actual,
                actual | {base: rules[base]},
                observed.evidence,
                hidden=self.inputs.hidden_on_restore,
            )
            self._check_rule_inventory(observed.evidence)

    def _check_rule_inventory(self, evidence: obs.ObservationEvidence) -> None:
        # Directory stamps cover late additions and removals of ignored names.
        members: dict[obs.RawPath, list[obs.ObservedEntry]] = {}
        for entry in evidence.entries:
            if entry.byte_digest is None or entry.path[-1] == obs._IGNORE:
                members.setdefault(entry.path[:-1], []).append(entry)

        def check(parent: int, path: obs.RawPath, stamp: obs.NativeStamp) -> None:
            obs._same(obs._stamp(os.fstat(parent)), stamp, path)
            for entry in members.get(path, ()):
                directory = entry.byte_digest is None
                flags = linux.DIRECTORY if directory else linux.PIN
                with obs._fd(linux.open_at(parent, entry.path[-1], flags)) as member:
                    if directory:
                        check(member, entry.path, entry.stamp)
                    else:
                        obs._same(obs._stamp(os.fstat(member)), entry.stamp, entry.path)
            obs._same(obs._stamp(os.fstat(parent)), stamp, path)

        with self.binding() as chain:
            check(chain[-1], (), evidence.root)

    def advance(self, action: RestoreAction, proof_serial: int) -> AppliedPair:
        event = self.metadata._event
        historical_action = action
        action = self._physical_action(action)
        with _native_errors(), self._survey(action) as pre:
            classification = self._classify(action, pre)
            if classification is PairClass.UNVERIFIED:
                raise StoreError(
                    "RecoveryRequired", "restore names lack an exact pre- or post-pair"
                )
            with self._descriptors(action, pre.keys) as (_, live, stage, _):
                self._check_tree(live, action.path[-1], pre.live, sync=True)
                self._check_tree(stage, action.slot, pre.slot, sync=True)
            # reopen both parents after syncing the sampled images
            with self._descriptors(action, pre.keys) as (_, live, stage, ancestors):
                self._check_tree(live, action.path[-1], pre.live)
                self._check_tree(stage, action.slot, pre.slot)
                if classification is PairClass.PRE:
                    event("restore-action-before-rename")
                    self._check_late_ignore_scope(action, live, stage, ancestors, pre)
                    self._rename(action, live, stage)
                    event("restore-action-renamed")
                _fsync(live)
                event("restore-action-live-synced")
                _fsync(stage)
                event("restore-action-stage-synced")

        with _native_errors(), self._survey(action) as post:
            if self._classify(action, post) is not PairClass.POST:
                raise ContentError(
                    Code.INTEGRITY, "restore post-pair verification failed"
                )
            observed = post.observation
            proof = self._proof(post.state, observed, post.keys)
            self.metadata._publish(observed.snapshot, observed.resolve)
            return post_pair(
                self.inputs.operation.identity,
                historical_action,
                proof_serial,
                observed.snapshot,
                proof,
                generation=self.staged.generation,
            )
