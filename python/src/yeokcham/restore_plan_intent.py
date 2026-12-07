"""Bounded, durable restore intent before observation and executable planning."""

import hashlib
from dataclasses import dataclass
from typing import Self

from . import codec
from .errors import Code, ContentError, require
from .identities import (
    CaptureId,
    Identity,
    RecordId,
    RepositoryId,
    SnapshotId,
    WorkspaceId,
)

type UpdateChoices = tuple[tuple[tuple[bytes, ...], bool], ...]

MAX_INTENT_BYTES = 512
_DOMAIN = b"yeokcham/restore-plan-intent/v1\0"
_REBOUND_DOMAIN = b"yeokcham/restore-plan-intent/v2\0"
_SELECTED_DOMAIN = b"yeokcham/restore-plan-intent/v3\0"
_UPDATE_DOMAIN = b"yeokcham/restore-plan-intent/v4\0"
_CARRY_DOMAIN = b"yeokcham/restore-plan-intent/v5\0"
_TAG = 13
_VERSION = 1
_MAX_VERSION = 2**63 - 1
_MAX_SEQUENCE = _MAX_VERSION - 1


class RestorePlanIntentId(Identity):
    """Identity of the exact historical inputs to future Plan preparation."""


def _raw(value: object, size: int) -> bytes:
    if type(value) is not bytes or len(value) != size:
        raise ContentError(Code.INVALID_CONTENT, "restore intent byte field width")
    return value


def _counter(value: object, maximum: int) -> int:
    if type(value) is not int or not 0 <= value <= maximum:
        raise ContentError(
            Code.INVALID_CONTENT, "restore intent counter outside bounds"
        )
    return value


@dataclass(frozen=True)
class RestorePlanIntent:
    repository: RepositoryId
    attachment_claim: bytes
    attachment_seal: bytes
    attachment_token: bytes
    version: int
    source: CaptureId
    source_state: SnapshotId
    next_sequence: int | None
    target: CaptureId
    target_state: SnapshotId
    rebind: bytes | None = None
    selection: bytes | None = None
    accepted: tuple[RecordId, SnapshotId, bytes] | None = None
    carry: tuple[SnapshotId, bytes] | None = None

    def __post_init__(self) -> None:
        require(
            type(self.repository) is RepositoryId
            and type(self.source) is CaptureId
            and type(self.target) is CaptureId
            and type(self.source_state) is SnapshotId
            and type(self.target_state) is SnapshotId,
            Code.INVALID_CONTENT,
            "restore intent requires exact repository, Save and State identities",
        )
        require(
            self.source.workspace == self.target.workspace,
            Code.INVALID_CONTENT,
            "restore intent Saves must share a Space",
        )
        _raw(self.attachment_claim, 32)
        _raw(self.attachment_seal, 32)
        _raw(self.attachment_token, 16)
        _counter(self.version, _MAX_VERSION)
        _counter(self.source.sequence, _MAX_SEQUENCE)
        _counter(self.target.sequence, _MAX_SEQUENCE)
        if self.next_sequence is not None:
            _counter(self.next_sequence, _MAX_SEQUENCE)
        if self.rebind is not None:
            _raw(self.rebind, 32)
        if self.selection is not None:
            _raw(self.selection, 32)
        if self.accepted is not None:
            record, state, key = self.accepted
            _raw(key, 32)
            require(
                type(record) is RecordId
                and type(state) is SnapshotId
                and self.selection is None
                and (self.source, self.source_state)
                == (self.target, self.target_state),
                Code.INVALID_CONTENT,
                "checkout update must start from its exact private base",
            )
        if self.carry is not None:
            base, choices = self.carry
            _raw(choices, 32)
            require(
                self.accepted is not None and type(base) is SnapshotId,
                Code.INVALID_CONTENT,
                "carry requires an exact accepted update and previous team State",
            )

    @property
    def workspace(self) -> WorkspaceId:
        return self.source.workspace

    @property
    def committed_cursor(self) -> tuple[CaptureId, SnapshotId]:
        if self.selection is not None:
            return self.source, self.source_state
        return self.target, self.target_state

    @property
    def materialization_state(self) -> SnapshotId:
        return self.target_state if self.accepted is None else self.accepted[1]

    @property
    def identity(self) -> RestorePlanIntentId:
        domain = {
            1: _DOMAIN,
            2: _REBOUND_DOMAIN,
            3: _SELECTED_DOMAIN,
            4: _UPDATE_DOMAIN,
            5: _CARRY_DOMAIN,
        }[self._wire_version]
        return RestorePlanIntentId(hashlib.sha256(domain + self.encode()).digest())

    @property
    def _wire_version(self) -> int:
        if self.carry is not None:
            return 5
        if self.accepted is not None:
            return 4
        if self.selection is not None:
            return 3
        return _VERSION if self.rebind is None else 2

    def encode(self) -> bytes:
        value: list[codec.Value] = [
            _TAG,
            self._wire_version,
            self.repository.raw,
            self.workspace.raw,
            self.attachment_claim,
            self.attachment_seal,
            self.attachment_token,
            self.version,
            self.source.sequence,
            self.source_state.raw,
            self.next_sequence,
            self.target.sequence,
            self.target_state.raw,
        ]
        if self._wire_version >= 2:
            value.append(self.rebind)
        if self._wire_version >= 3:
            value.append(self.selection)
        if self.accepted is not None:
            record, state, key = self.accepted
            value.append([record.raw, state.raw, key])
        if self.carry is not None:
            base, choices = self.carry
            value.append([base.raw, choices])
        return codec.encode(value)

    @classmethod
    def decode(cls, raw: bytes) -> Self:
        value = codec.decode(raw, max_bytes=MAX_INTENT_BYTES, max_items=24, max_depth=2)
        if type(value) is not list or len(value) not in (13, 14, 15, 16, 17):
            raise ContentError(Code.INVALID_ENCODING, "restore intent array shape")
        (
            tag,
            version,
            repository,
            space,
            claim,
            seal,
            token,
            expected_version,
            source,
            source_state,
            next_sequence,
            target,
            target_state,
        ) = value[:13]
        require(
            type(tag) is int
            and tag == _TAG
            and type(version) is int
            and version == len(value) - 12,
            Code.UNSUPPORTED,
            "restore intent kind or version",
        )
        workspace = WorkspaceId(_raw(space, 16))
        accepted = None
        if len(value) >= 16:
            coordinates = value[15]
            require(
                type(coordinates) is list and len(coordinates) == 3,
                Code.INVALID_ENCODING,
                "checkout update record and State",
            )
            assert isinstance(coordinates, list)
            accepted = (
                RecordId(_raw(coordinates[0], 32)),
                SnapshotId(_raw(coordinates[1], 32)),
                _raw(coordinates[2], 32),
            )
        carry = None
        if version == 5:
            coordinates = value[16]
            if type(coordinates) is not list or len(coordinates) != 2:
                raise ContentError(Code.INVALID_ENCODING, "checkout update carry scope")
            carry = SnapshotId(_raw(coordinates[0], 32)), _raw(coordinates[1], 32)
        intent = cls(
            repository=RepositoryId(_raw(repository, 32)),
            attachment_claim=_raw(claim, 32),
            attachment_seal=_raw(seal, 32),
            attachment_token=_raw(token, 16),
            version=_counter(expected_version, _MAX_VERSION),
            source=CaptureId(workspace, _counter(source, _MAX_SEQUENCE)),
            source_state=SnapshotId(_raw(source_state, 32)),
            next_sequence=None
            if next_sequence is None
            else _counter(next_sequence, _MAX_SEQUENCE),
            target=CaptureId(workspace, _counter(target, _MAX_SEQUENCE)),
            target_state=SnapshotId(_raw(target_state, 32)),
            rebind=None
            if len(value) == 13 or value[13] is None
            else _raw(value[13], 32),
            selection=None
            if len(value) < 15 or value[14] is None
            else _raw(value[14], 32),
            accepted=accepted,
            carry=carry,
        )
        require(intent.encode() == raw, Code.NONCANONICAL, "restore intent bytes")
        return intent
