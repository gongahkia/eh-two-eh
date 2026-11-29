"""Account for displaced originals in superseded numbered Safety stages."""

import sqlite3
from bisect import bisect_left
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal, cast

from . import codec
from . import observation as obs
from .attachment_control import NativeKey, _array
from .attachment_reader import _AttachmentMetadata
from .attachment_writer import _native_errors
from .identities import ContentId, SnapshotId
from .object_files import StoreError
from .restore_apply_control import decode_action_wire, decode_path
from .restore_apply_native import _original_keys
from .restore_applying_store import _Application, _publish_observation, _read_evidence
from .restore_materialized_native import (
    MaterializationProblem,
    _members,
    _survey_errors,
)
from .restore_prepared_store import _private_stage
from .restore_recovery_control import RecoveryIntent
from .restore_recovery_native import _matches, _physical_binding
from .restore_safety_native import safety_stage_digest
from .restore_stage import StageSurvey
from .restore_staged_plan import StageInputs, _decode_control, _digest, _encode, _keys


@dataclass(frozen=True)
class RecoveryStage:
    generation: int
    native: NativeKey
    state: SnapshotId
    evidence: ContentId
    digest: bytes

    def row(self) -> tuple[int, bytes, bytes, bytes, bytes]:
        return (
            self.generation,
            _encode(self.native.value()),
            self.state.raw,
            self.evidence.raw,
            self.digest,
        )


def read_numbered_stages(
    db: sqlite3.Connection, context: _Application, serial: int
) -> tuple[RecoveryStage, ...]:
    if not context.numbered_recovery:
        return ()
    return tuple(
        RecoveryStage(
            generation,
            NativeKey.parse(_decode_control(native), kind=2),
            SnapshotId(state),
            ContentId(evidence),
            digest,
        )
        for generation, native, state, evidence, digest in db.execute(
            """SELECT generation,native,state,evidence,digest FROM restore_recovery_numbered
               WHERE operation=? AND paused_serial=? ORDER BY generation""",
            (context.operation.identity.raw, serial),
        )
    )


@dataclass(frozen=True)
class PriorStage:
    generation: int
    native: NativeKey
    intent: bytes
    observation: ContentId
    initial_stage: ContentId
    initial_digest: bytes
    authorized: int | None
    acknowledged: int
    previous: RecoveryStage | None


def prior_numbered_stages(
    db: sqlite3.Connection, context: _Application, generation: int
) -> tuple[PriorStage, ...]:
    if not context.numbered_recovery or generation == 1:
        return ()
    operation = context.operation.identity.raw
    pause = db.execute(
        "SELECT paused_serial FROM restore_recovery_generation WHERE operation=? AND generation=?",
        (operation, generation - 1),
    ).fetchone()
    if pause is None:
        raise StoreError("InvalidStore", "missing predecessor for numbered retention")
    previous = {
        stage.generation: stage for stage in read_numbered_stages(db, context, pause[0])
    }
    return tuple(
        PriorStage(
            number,
            NativeKey.parse(_decode_control(native), kind=2),
            wire,
            ContentId(observation),
            ContentId(evidence),
            digest,
            authorized,
            acknowledged,
            previous.get(number),
        )
        for number, native, wire, observation, evidence, digest, authorized, acknowledged in db.execute(
            """SELECT r.generation,r.native,i.wire,i.observation,s.evidence,s.evidence_digest,
                      a.action_count,(SELECT count(*) FROM restore_safety_pair p
                                      WHERE p.operation=r.operation AND p.generation=r.generation)
               FROM restore_safety_ready r JOIN restore_recovery_intent i ON i.digest=r.intent
               JOIN restore_safety_stage s ON s.intent=r.intent
               LEFT JOIN restore_safety_attempt a USING(operation,generation)
               WHERE r.operation=? AND r.generation<? ORDER BY r.generation""",
            (operation, generation),
        )
    )


def _stage_keys(
    entries: list[codec.Value], *, expected_size: int
) -> dict[obs.RawPath, NativeKey]:
    keys = {}
    for value in entries:
        entry = _array(value, expected_size)
        path = decode_path(entry[0])
        if path in keys:
            raise StoreError(
                "InvalidStore", "numbered retention inventory repeats a path"
            )
        kind = _array(entry[1], 8)[5]
        if type(kind) is not int or kind not in (0, 1, 2):
            raise StoreError("InvalidStore", "invalid numbered retention native kind")
        keys[path] = NativeKey.parse(entry[1], kind=cast(Literal[0, 1, 2], kind))
    return keys


def _pinned(
    metadata: _AttachmentMetadata, context: _Application, stage: RecoveryStage
) -> tuple[bytes, dict[obs.RawPath, NativeKey]]:
    metadata._verify(stage.state)
    wire = _read_evidence(metadata, stage.evidence)
    row = _array(_decode_control(wire), 7)
    if stage.digest != _digest(b"restore-recovery-numbered", b"v1", wire) or row[
        :5
    ] != [
        1,
        context.operation.identity.raw,
        stage.generation,
        stage.native.value(),
        stage.state.raw,
    ]:
        raise StoreError(
            "InvalidStore", "numbered retention differs from its pinned evidence"
        )
    return wire, _stage_keys(_array(row[6]), expected_size=3)


def _expected_keys(
    metadata: _AttachmentMetadata, context: _Application, stage: PriorStage
) -> tuple[
    dict[obs.RawPath, NativeKey], dict[obs.RawPath, NativeKey], frozenset[NativeKey]
]:
    if stage.previous is not None:
        if stage.previous.native != stage.native:
            raise StoreError(
                "InvalidStore", "numbered retention stage identity changed"
            )
        _, keys = _pinned(metadata, context, stage.previous)
        return keys, keys, frozenset()

    intent = RecoveryIntent.decode(stage.intent)
    raw = _read_evidence(metadata, stage.initial_stage)
    observed = _read_evidence(metadata, stage.observation)
    if (
        intent.operation != context.operation.identity
        or intent.generation != stage.generation
        or safety_stage_digest(raw) != stage.initial_digest
        or _digest(b"observation", b"v2", observed) != intent.observation
        or (stage.authorized is not None and stage.authorized != len(intent.actions))
        or not 0 <= stage.acknowledged <= (stage.authorized or 0)
    ):
        raise StoreError("InvalidStore", "invalid superseded Safety move authority")
    row = _array(_decode_control(raw), 6)
    if row[:4] != [1, intent.operation.raw, stage.generation, stage.native.value()]:
        raise StoreError("InvalidStore", "Safety stage inventory has the wrong scope")
    initial = _stage_keys(_array(row[5]), expected_size=6)
    if not stage.authorized:
        return initial, initial, frozenset()

    # The durable prefix moved. At most the next ordinal can have moved without
    # an acknowledgment. Account for its whole subtree under either placement.
    originals = _original_keys(observed)
    original_paths = sorted(originals)
    slots: dict[bytes, dict[obs.RawPath, NativeKey]] = {}
    for path, key in initial.items():
        slots.setdefault(path[0], {})[path] = key

    def inventory() -> dict[obs.RawPath, NativeKey]:
        return {
            path: key for entries in slots.values() for path, key in entries.items()
        }

    for ordinal in range(min(stage.acknowledged + 1, stage.authorized)):
        action = decode_action_wire(
            intent.actions[ordinal],
            intent.operation,
            stage.generation,
            ordinal,
            stage.native,
        )
        originals_in_slot = {}
        if action.before is not None:
            if originals.get(action.path) != action.before.key:
                raise StoreError(
                    "InvalidStore", "Safety preimage lacks its original identity"
                )
            index = bisect_left(original_paths, action.path)
            depth = len(action.path)
            while index < len(original_paths):
                path = original_paths[index]
                if path[:depth] != action.path:
                    break
                originals_in_slot[action.slot, *path[depth:]] = originals[path]
                index += 1
        if ordinal == stage.acknowledged:
            pre = inventory()
            slots[action.slot] = originals_in_slot
            return pre, inventory(), frozenset(originals_in_slot.values())
        slots[action.slot] = originals_in_slot
    pre = inventory()
    return pre, pre, frozenset()


@contextmanager
def _observe(
    metadata: _AttachmentMetadata,
    context: _Application,
    inputs: StageInputs,
    generation: int,
    key: NativeKey,
    *,
    sync: bool,
) -> Iterator[tuple[obs.ObservedDirectory, dict[obs.RawPath, NativeKey], bytes]]:
    if key.scope != context.prepared.staged.stage.scope:
        raise StoreError(
            "InvalidStore", "numbered stage has a different recorded scope"
        )
    private = _private_stage(metadata, inputs)
    actual = key.in_scope(inputs.binding.keys[-1].scope)
    leaf = str(generation).encode("ascii")
    with _native_errors(), private.observe(leaf, actual) as stage:
        keys = _keys(stage.evidence, actual)
        keys.pop(())
        with private._owner() as owner, private._generation(owner, leaf, actual) as fd:
            _members(fd, {path[0] for path in keys})
        if sync:
            private.sync(leaf, actual, StageSurvey(stage.snapshot, stage.evidence))
        keys = {path: member.in_scope(key.scope) for path, member in keys.items()}
        yield (
            stage,
            keys,
            _encode(
                [
                    1,
                    context.operation.identity.raw,
                    generation,
                    key.value(),
                    stage.snapshot.raw,
                    [stage.evidence.root.mode, stage.evidence.root.links],
                    [
                        [list(entry.path), keys[entry.path].value(), entry.stamp.mode]
                        for entry in sorted(
                            stage.evidence.entries, key=lambda entry: entry.path
                        )
                    ],
                ]
            ),
        )
        with private.observe(leaf, actual) as again:
            if not _matches(stage, again):
                raise StoreError(
                    "RecoveryRequired", "numbered retention changed during verification"
                )


@dataclass(frozen=True)
class NumberedCapture:
    stages: tuple[RecoveryStage, ...]
    retained_keys: frozenset[NativeKey]
    pending_originals: frozenset[NativeKey]


def capture_numbered_stages(
    metadata: _AttachmentMetadata, context: _Application, stages: tuple[PriorStage, ...]
) -> NumberedCapture:
    if not stages:
        return NumberedCapture((), frozenset(), frozenset())
    inputs, _ = _physical_binding(metadata, context)
    retained = []
    accounted: set[NativeKey] = set()
    required: set[NativeKey] = set()
    for stage in stages:
        pre, post, pending_originals = _expected_keys(metadata, context, stage)
        with _observe(
            metadata, context, inputs, stage.generation, stage.native, sync=True
        ) as (
            tree,
            keys,
            wire,
        ):
            if keys != pre and keys != post:
                raise StoreError(
                    "RecoveryRequired",
                    "unlocated original in a superseded Safety stage",
                )
            if keys != post:
                required.update(pending_originals)
            metadata._publish(tree.snapshot, tree.resolve)
            retained.append(
                RecoveryStage(
                    stage.generation,
                    stage.native,
                    tree.snapshot,
                    _publish_observation(metadata, wire),
                    _digest(b"restore-recovery-numbered", b"v1", wire),
                )
            )
            accounted.update(keys.values())
    return NumberedCapture(tuple(retained), frozenset(accounted), frozenset(required))


def verify_numbered_stages(
    metadata: _AttachmentMetadata,
    context: _Application,
    stages: tuple[RecoveryStage, ...],
    *,
    sync: bool = False,
) -> frozenset[NativeKey]:
    if not stages:
        return frozenset()
    accounted: set[NativeKey] = set()
    with _survey_errors("retention"):
        inputs, _ = _physical_binding(metadata, context)
        for stage in stages:
            pinned, _ = _pinned(metadata, context, stage)
            with _observe(
                metadata, context, inputs, stage.generation, stage.native, sync=sync
            ) as (
                _,
                keys,
                wire,
            ):
                if wire != pinned:
                    raise MaterializationProblem(
                        "retention",
                        "superseded Safety stage differs from the exact plan",
                    )
                accounted.update(keys.values())
    return frozenset(accounted)
