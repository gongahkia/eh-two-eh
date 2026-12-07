"""Canonical M2.3A Plan and native preimage records for generation zero."""

import hashlib
from dataclasses import dataclass

from . import codec
from .attachment_control import AttachmentBinding, NativeKey, _array, _bytes, _decode
from .attachment_reader import AttachmentEvidence
from .errors import Code, ContentError, require
from .identities import Identity, SnapshotId
from .observation import (
    DEFAULT_LIMITS,
    MEDIUM_LIMITS,
    FixedRules,
    ObservationEvidence,
    ObservationLimits,
    ObservedDirectory,
    RawPath,
)
from .restore_operation_progress import MAX_SERIAL
from .restore_operation_store import RestoreOperation
from .restore_retention_store import RetentionCheckpoint
from .restore_stage import (
    ActionPath,
    StageEntry,
    StageState,
    StageSurvey,
    _slot,
    stage_snapshot,
)

_MAX_CONTROL = 8 * 1024 * 1024
_MAX_ITEMS = 131200


def limit_fields(limits: ObservationLimits) -> list[codec.Value]:
    return [
        limits.depth,
        limits.entries,
        limits.path_bytes,
        limits.source_bytes,
        limits.object_bytes,
        limits.objects,
    ]


_LIMITS = limit_fields(DEFAULT_LIMITS)


class StagedPlanId(Identity):
    pass


class StalePreimage(ContentError):
    pass


@dataclass(frozen=True)
class StageInputs:
    operation: RestoreOperation
    attachment: AttachmentEvidence
    checkpoint: RetentionCheckpoint
    compact_observation: bool = False
    ignore_rules: FixedRules | None = None
    limits: ObservationLimits = DEFAULT_LIMITS
    before_rules: FixedRules | None = None
    hidden_on_restore: frozenset[RawPath] = frozenset()
    revealed_on_restore: frozenset[RawPath] = frozenset()

    @property
    def binding(self) -> AttachmentBinding:
        claim, seal = self.attachment.claim, self.attachment.seal
        assert seal is not None
        return AttachmentBinding(
            (*claim.parent.components, claim.leaf), (*claim.parent.keys, seal.root)
        )


@dataclass(frozen=True)
class StagedRestore:
    identity: StagedPlanId
    capture_key: bytes
    serial: int
    stage: NativeKey
    nonce: bytes
    observation: bytes
    actions: tuple[bytes, ...]
    plan: bytes


def _encode(value: codec.Value) -> bytes:
    raw = codec.encode(value)
    _decode_control(raw)
    return raw


def _decode_control(raw: bytes) -> codec.Value:
    value = _decode(raw, max_bytes=_MAX_CONTROL, max_items=_MAX_ITEMS, max_depth=24)
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending.extend(item)
        else:
            require(
                item is None
                or type(item) is bytes
                or (type(item) is int and item >= 0),
                Code.INVALID_ENCODING,
                "unsupported restore control scalar",
            )
    return value


def encode_observation(inputs: StageInputs, observation: list[codec.Value]) -> bytes:
    if not inputs.compact_observation:
        return _encode(observation)
    # The approved root in the header supplies boot, mount and device for
    # every entry. Keep per-entry kind and handle without repeating scope.
    root = inputs.binding.keys[-1].value()
    rows: list[codec.Value] = []
    for value in _array(observation[11]):
        path, image, size, modified, changed = _array(value, 5)
        key, mode, reference = _array(image, 3)
        native = _array(key, 8)
        require(
            native[:5] == root[:5] and native[6] == root[6],
            Code.INTEGRITY,
            "compact observation native scope differs",
        )
        rows.append(
            [path, [[native[5], native[7]], mode, reference], size, modified, changed]
        )
    return _encode([2, 2, *observation[2:11], rows])


def decode_observation(raw: bytes, *, compact: bool | None = None) -> list[codec.Value]:
    value = _array(_decode_control(raw), 12)
    require(
        value[0] == 2
        and value[1] in (1, 2)
        and (compact is None or (value[1] == 2) == compact),
        Code.INVALID_CONTENT,
        "restore observation format",
    )
    if value[1] == 1:
        return value
    binding = AttachmentBinding.parse(value[4])
    root = binding.keys[-1].value()
    handle_size = len(binding.keys[-1].handle)
    encoded = _array(value[11])
    budget = observation_limits(value)
    require(
        len(encoded) <= budget.entries,
        Code.RESOURCE_LIMIT,
        "restore observation entry count",
    )
    rows: list[codec.Value] = []
    for entry in encoded:
        path, image, size, modified, changed = _array(entry, 5)
        key, mode, reference = _array(image, 3)
        kind, handle = _array(key, 2)
        require(
            type(kind) is int and kind in (0, 1, 2),
            Code.INVALID_CONTENT,
            "compact observation native kind",
        )
        native: list[codec.Value] = [
            *root[:5],
            kind,
            root[6],
            _bytes(handle, handle_size, handle_size),
        ]
        rows.append([path, [native, mode, reference], size, modified, changed])
    return [2, 1, *value[2:11], rows]


def observation_limits(value: list[codec.Value]) -> ObservationLimits:
    if value[10] == limit_fields(DEFAULT_LIMITS):
        return DEFAULT_LIMITS
    if value[1] == 2 and value[10] == limit_fields(MEDIUM_LIMITS):
        return MEDIUM_LIMITS
    raise ContentError(Code.INVALID_CONTENT, "unknown restore observation limits")


def stored_observation_limits(raw: bytes) -> ObservationLimits:
    return observation_limits(_array(_decode_control(raw), 12))


def _digest(kind: bytes, version: bytes, raw: bytes) -> bytes:
    return hashlib.sha256(b"yeokcham/" + kind + b"/" + version + b"\0" + raw).digest()


def _plan_prefix(inputs: StageInputs, observation: bytes) -> list[codec.Value]:
    op = inputs.operation
    intent = op.plan.intent
    checkpoint = inputs.checkpoint
    return [
        0,
        1,
        intent.repository.raw,
        intent.workspace.raw,
        0,
        op.identity.raw,
        [intent.workspace.raw, intent.target.sequence],
        checkpoint.target.raw,
        [intent.version, intent.source.sequence, intent.next_sequence],
        intent.attachment_token,
        inputs.binding.value(),
        _digest(b"observation", b"v2", observation),
        checkpoint.baseline.raw,
        checkpoint.working.raw,
        checkpoint.working.raw,
        limit_fields(inputs.limits),
        0,
    ]


def _observation_prefix(
    inputs: StageInputs, snapshot: SnapshotId | None = None
) -> list[codec.Value]:
    intent = inputs.operation.plan.intent
    return [
        2,
        1,
        intent.repository.raw,
        intent.workspace.raw,
        inputs.binding.value(),
        (inputs.checkpoint.working if snapshot is None else snapshot).raw,
    ]


def _control_items(value: codec.Value) -> int:
    return 1 + sum(map(_control_items, value)) if isinstance(value, list) else 1


def check_observation_budget(
    inputs: StageInputs,
    working: StageState,
    target: StageState,
    actions: tuple[ActionPath, ...],
) -> None:
    """Charge the frozen observation shape before staging a restore."""
    header = _control_items(
        [
            *_observation_prefix(inputs),
            None,
            None,
            0,
            0,
            limit_fields(inputs.limits),
            [],
        ]
    )
    # Each row's only variable item count is the number of raw path components.
    key: list[codec.Value] = (
        [0, b""] if inputs.compact_observation else inputs.binding.keys[-1].value()
    )
    row = _control_items([[], [key, 0, b""], None, None, None])
    roots = {action.path for action in actions}

    def count(state: StageState) -> tuple[int, dict[RawPath, int]]:
        total = 0
        covered: dict[RawPath, int] = {}
        for path in state.entries:
            weight = row + len(path)
            total += weight
            for depth in range(1, len(path) + 1):
                ancestor = path[:depth]
                if ancestor in roots:
                    covered[ancestor] = covered.get(ancestor, 0) + weight
                    break
        return total, covered

    items, before = count(working)
    _, after = count(target)
    items += header
    require(
        items <= _MAX_ITEMS,
        Code.RESOURCE_LIMIT,
        "restore observation exceeds control item budget",
    )
    for action in actions:
        path = action.path
        items += after.get(path, 0) - before.get(path, 0)
        require(
            items <= _MAX_ITEMS,
            Code.RESOURCE_LIMIT,
            "restore intermediate observation exceeds control item budget",
        )


def _timestamp(ns: int) -> int | None:
    return ns if 0 <= ns <= MAX_SERIAL else None


def _keys(evidence: ObservationEvidence, root: NativeKey) -> dict[RawPath, NativeKey]:
    require(evidence.root_key == root, Code.INTEGRITY, "surveyed root identity changed")
    keys: dict[RawPath, NativeKey] = {(): root}
    seen = {root}
    for entry in evidence.entries:
        key = entry.key
        require(
            key is not None and key.scope == root.scope,
            Code.INTEGRITY,
            "survey lacks exact entry key",
        )
        assert key is not None
        require(
            key not in seen and (key.kind == 2 or entry.stamp.links == 1),
            Code.INVALID_CONTENT,
            "aliased native restore entry",
        )
        seen.add(key)
        keys[entry.path] = key
    return keys


def _image(entry: StageEntry, key: NativeKey) -> list[codec.Value]:
    required = 2 if entry.mode == 3 else 1 if entry.mode == 2 else 0
    require(
        key.kind == required, Code.INTEGRITY, "native image kind differs from State"
    )
    return [key.value(), entry.mode, entry.reference.raw]


def _observation(
    inputs: StageInputs,
    working: StageState,
    live: ObservedDirectory,
    keys: dict[RawPath, NativeKey],
) -> list[codec.Value]:
    evidence = live.evidence
    return [
        *_observation_prefix(inputs, live.snapshot),
        _timestamp(evidence.started_ns),
        _timestamp(evidence.finished_ns),
        evidence.elapsed_ns,
        0,
        limit_fields(inputs.limits),
        _observation_entries(working, evidence, keys),
    ]


def _observation_entries(
    state: StageState, evidence: ObservationEvidence, keys: dict[RawPath, NativeKey]
) -> list[codec.Value]:
    entries: list[codec.Value] = []
    for entry in sorted(evidence.entries, key=lambda entry: entry.path):
        image = state.entries[entry.path]
        entries.append(
            [
                list(entry.path),
                _image(image, keys[entry.path]),
                None if image.mode == 3 else entry.stamp.size,
                _timestamp(entry.stamp.modified_ns),
                _timestamp(entry.stamp.changed_ns),
            ]
        )
    return entries


def _actions(
    inputs: StageInputs,
    paths: tuple[ActionPath, ...],
    live_keys: dict[RawPath, NativeKey],
    stage_keys: dict[RawPath, NativeKey],
    stage: NativeKey,
    *,
    generation: int = 0,
) -> tuple[bytes, ...]:
    result = []
    for ordinal, action in enumerate(paths):
        path, before, after = action.path, action.before, action.after
        leaf = _slot(ordinal)
        slot: codec.Value = [stage.value(), leaf]
        preimage = None if before is None else _image(before, live_keys[path])
        postimage = None if after is None else _image(after, stage_keys[(leaf,)])
        kind = 0 if before is None else 2 if after is None else 1
        result.append(
            _encode(
                [
                    1,
                    1,
                    inputs.operation.identity.raw,
                    generation,
                    ordinal,
                    list(path),
                    live_keys[path[:-1]].value(),
                    preimage,
                    postimage,
                    None if after is None else slot,
                    None if before is None else slot,
                    kind,
                    3,
                ]
            )
        )
    return tuple(result)


def build_plan(
    inputs: StageInputs,
    nonce: bytes,
    live: ObservedDirectory,
    working: StageState,
    staged: StageSurvey,
    generation: NativeKey,
    paths: tuple[ActionPath, ...],
    affected: tuple[RawPath, ...],
    *,
    historical: StagedRestore | None = None,
) -> StagedRestore:
    if live.snapshot != inputs.checkpoint.working:
        raise StalePreimage(
            Code.INVALID_CONTENT, "working State changed since retention"
        )
    if staged.snapshot != stage_snapshot(paths):
        raise ContentError(
            Code.INTEGRITY, "private stage differs from exact postimages"
        )
    live_keys = _keys(live.evidence, inputs.binding.keys[-1])
    stage_keys = _keys(staged.evidence, generation)
    proof = _observation(inputs, working, live, live_keys)
    if historical is not None:
        previous = decode_observation(
            historical.observation, compact=inputs.compact_observation
        )
        if proof[:6] != previous[:6] or proof[9:] != previous[9:]:
            raise StalePreimage(
                Code.INTEGRITY, "live preimage identity or attributes changed"
            )
        proof[6:9] = previous[6:9]
    observation = encode_observation(inputs, proof)
    actions = _actions(inputs, paths, live_keys, stage_keys, generation)
    plan = _encode(
        [
            *_plan_prefix(inputs, observation),
            [list(path) for path in affected],
            [],
            [_digest(b"restore-action", b"v1", action) for action in actions],
            nonce,
        ]
    )
    return StagedRestore(
        StagedPlanId(_digest(b"plan", b"v2", plan)),
        inputs.checkpoint.capture_key,
        inputs.checkpoint.serial,
        generation,
        nonce,
        observation,
        actions,
        plan,
    )


def encode_actions(actions: tuple[bytes, ...]) -> bytes:
    return _encode(list(actions))


def decode_plan(
    inputs: StageInputs,
    identity: bytes,
    generation: bytes,
    observation: bytes,
    action_bytes: bytes,
    plan: bytes,
) -> StagedRestore:
    scoped = inputs.binding.keys[-1].scope
    stage = NativeKey.parse(_decode_control(generation), kind=2)
    require(stage.scope == scoped, Code.INVALID_CONTENT, "restore stage scope")
    observed = decode_observation(observation, compact=inputs.compact_observation)
    require(
        observed[:6] == _observation_prefix(inputs)
        and observed[9:11] == [0, limit_fields(inputs.limits)],
        Code.INVALID_CONTENT,
        "restore observation scope",
    )
    require(
        all(item is None or type(item) is int for item in observed[6:8])
        and type(observed[8]) is int
        and isinstance(observed[11], list),
        Code.INVALID_CONTENT,
        "restore observation time or entry fields",
    )
    values = _array(_decode_control(plan), 21)
    require(
        values[:17] == _plan_prefix(inputs, observation)
        and values[18] == []
        and _digest(b"plan", b"v2", plan) == identity,
        Code.INVALID_CONTENT,
        "restore Plan projection",
    )
    action_values = _array(_decode_control(action_bytes))
    require(
        len(action_values) <= DEFAULT_LIMITS.entries,
        Code.RESOURCE_LIMIT,
        "restore action count",
    )
    actions = tuple(_bytes(raw, 1, _MAX_CONTROL) for raw in action_values)
    require(
        values[19] == [_digest(b"restore-action", b"v1", raw) for raw in actions],
        Code.INVALID_CONTENT,
        "restore action projection",
    )
    return StagedRestore(
        StagedPlanId(identity),
        inputs.checkpoint.capture_key,
        inputs.checkpoint.serial,
        stage,
        _bytes(values[20], 16, 16),
        observation,
        actions,
        plan,
    )
