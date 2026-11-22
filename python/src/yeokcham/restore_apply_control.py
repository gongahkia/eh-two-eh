"""Exact confirmation, action and post-pair controls for generation zero."""

from dataclasses import dataclass
from enum import IntEnum, StrEnum

from . import codec
from .attachment_control import NativeKey, _array, _bytes, _component
from .errors import Code, require
from .identities import RepositoryId, SnapshotId, WorkspaceId
from .observation import DEFAULT_LIMITS, RawPath
from .restore_operation_progress import RestoreOperationId
from .restore_stage import _slot
from .restore_staged_plan import (
    StagedPlanId,
    StagedRestore,
    _decode_control,
    _digest,
    _encode,
)


@dataclass(frozen=True)
class RestoreConfirmation:
    """The caller's explicit decision for one exact staged Plan."""

    operation: RestoreOperationId
    plan: StagedPlanId
    nonce: bytes

    def __post_init__(self) -> None:
        if (
            type(self.operation) is not RestoreOperationId
            or type(self.plan) is not StagedPlanId
        ):
            raise TypeError("exact operation and staged Plan identities required")
        _bytes(self.nonce, 16, 16)

    def encode(self, repository: RepositoryId, space: WorkspaceId) -> bytes:
        return _encode(
            [
                6,
                1,
                repository.raw,
                space.raw,
                self.operation.raw,
                0,
                self.plan.raw,
                self.nonce,
                0,
            ]
        )


class ActionKind(IntEnum):
    INSTALL = 0
    EXCHANGE = 1
    RETAIN = 2


class PairClass(StrEnum):
    PRE = "exact-pre"
    POST = "exact-post"
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class NativeImage:
    key: NativeKey
    mode: int
    reference: bytes

    def value(self) -> list[codec.Value]:
        return [self.key.value(), self.mode, self.reference]


@dataclass(frozen=True)
class RestoreAction:
    ordinal: int
    path: RawPath
    parent: NativeKey
    before: NativeImage | None
    after: NativeImage | None
    slot: bytes
    kind: ActionKind


def decode_path(value: codec.Value) -> RawPath:
    parts = _array(value)
    require(
        0 < len(parts) <= DEFAULT_LIMITS.depth,
        Code.INVALID_CONTENT,
        "restore path depth",
    )
    return tuple(_component(part, first=index == 0) for index, part in enumerate(parts))


def decode_image(value: codec.Value) -> NativeImage:
    raw, mode, reference = _array(value, 3)
    require(
        type(mode) is int and 0 <= mode <= 3, Code.INVALID_CONTENT, "restore image mode"
    )
    assert type(mode) is int
    key = NativeKey.parse(raw, kind=2 if mode == 3 else 1 if mode == 2 else 0)
    return NativeImage(key, mode, _bytes(reference, 32, 32))


def decode_action(
    staged: StagedRestore, operation: RestoreOperationId, ordinal: int
) -> RestoreAction:
    return decode_action_wire(
        staged.actions[ordinal], operation, 0, ordinal, staged.stage
    )


def decode_action_wire(
    wire: bytes,
    operation: RestoreOperationId,
    generation: int,
    ordinal: int,
    stage: NativeKey,
) -> RestoreAction:
    value = _array(_decode_control(wire), 13)
    require(
        value[:5] == [1, 1, operation.raw, generation, ordinal] and value[12] == 3,
        Code.INVALID_CONTENT,
        "restore action scope or flush policy",
    )
    path = decode_path(value[5])
    parent = NativeKey.parse(value[6], kind=2)
    before = None if value[7] is None else decode_image(value[7])
    after = None if value[8] is None else decode_image(value[8])
    require(
        before is not None or after is not None,
        Code.INVALID_CONTENT,
        "empty restore action",
    )
    kind = (
        ActionKind.INSTALL
        if before is None
        else (ActionKind.RETAIN if after is None else ActionKind.EXCHANGE)
    )
    slot = _slot(ordinal)
    location = [stage.value(), slot]
    require(
        value[9:12]
        == [
            None if after is None else location,
            None if before is None else location,
            int(kind),
        ]
        and parent.scope == stage.scope
        and all(
            image is None or image.key.scope == parent.scope
            for image in (before, after)
        )
        and (before is None or after is None or before.key != after.key),
        Code.INVALID_CONTENT,
        "restore action slot or native key mismatch",
    )
    return RestoreAction(ordinal, path, parent, before, after, slot, kind)


def _side(image: NativeImage | None) -> codec.Value:
    return [0] if image is None else [1, image.value()]


@dataclass(frozen=True)
class AppliedPair:
    ordinal: int
    serial: int
    state: SnapshotId
    observation: bytes
    wire: bytes

    @property
    def digest(self) -> bytes:
        return _digest(b"restore-pair", b"v1", self.wire)


def post_pair(
    operation: RestoreOperationId,
    action: RestoreAction,
    serial: int,
    state: SnapshotId,
    observation: bytes,
    *,
    generation: int = 0,
) -> AppliedPair:
    wire = _encode(
        [
            3,
            1,
            operation.raw,
            generation,
            serial,
            action.ordinal,
            _digest(b"observation", b"v2", observation),
            1,
            _side(action.after),
            [0],
            _side(action.before),
            3,
            None,
        ]
    )
    return AppliedPair(action.ordinal, serial, state, observation, wire)
