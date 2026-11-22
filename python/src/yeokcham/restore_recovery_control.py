"""Canonical keep-current Recovery intent and explicit confirmation."""

from dataclasses import dataclass
from typing import Self

from .attachment_control import _array, _bytes
from .errors import Code, require
from .identities import Identity, RepositoryId, SnapshotId, WorkspaceId
from .restore_operation_progress import MAX_SERIAL, RestoreOperationId
from .restore_staged_plan import (
    _LIMITS,
    StagedPlanId,
    _decode_control,
    _digest,
    _encode,
)


class RecoveryIntentId(Identity):
    pass


@dataclass(frozen=True)
class RecoveryIntent:
    repository: RepositoryId
    workspace: WorkspaceId
    operation: RestoreOperationId
    generation: int
    original_plan: StagedPlanId
    paused_serial: int
    observation: bytes
    safety: SnapshotId
    result: SnapshotId
    evidence: tuple[bytes, ...]
    nonce: bytes

    def __post_init__(self) -> None:
        require(
            type(self.repository) is RepositoryId
            and type(self.workspace) is WorkspaceId
            and type(self.operation) is RestoreOperationId
            and type(self.original_plan) is StagedPlanId
            and type(self.safety) is SnapshotId
            and type(self.result) is SnapshotId
            and type(self.generation) is int
            and 1 <= self.generation <= MAX_SERIAL
            and type(self.paused_serial) is int
            and 0 < self.paused_serial < MAX_SERIAL
            and type(self.evidence) is tuple
            and 0 < len(self.evidence) <= 8192,
            Code.INVALID_CONTENT,
            "invalid Recovery scope or evidence bounds",
        )
        _bytes(self.observation, 32, 32)
        _bytes(self.nonce, 16, 16)
        for digest in self.evidence:
            _bytes(digest, 32, 32)
        require(
            self.evidence == tuple(sorted(set(self.evidence))),
            Code.INVALID_CONTENT,
            "Recovery evidence must be sorted and unique",
        )

    def encode(self) -> bytes:
        return _encode(
            [
                5,
                1,
                self.repository.raw,
                self.workspace.raw,
                self.operation.raw,
                self.generation,
                self.original_plan.raw,
                self.paused_serial,
                0,
                self.observation,
                self.safety.raw,
                self.result.raw,
                _LIMITS,
                [],
                [],
                list(self.evidence),
                self.nonce,
            ]
        )

    @property
    def identity(self) -> RecoveryIntentId:
        return RecoveryIntentId(_digest(b"restore-recovery", b"v1", self.encode()))

    @classmethod
    def decode(cls, raw: bytes) -> Self:
        row = _array(_decode_control(raw), 17)
        require(
            row[:2] == [5, 1] and row[8] == 0 and row[12:15] == [_LIMITS, [], []],
            Code.INVALID_CONTENT,
            "invalid keep-current Recovery control",
        )
        generation, paused = row[5], row[7]
        require(
            type(generation) is int and type(paused) is int,
            Code.INVALID_CONTENT,
            "invalid Recovery counters",
        )
        assert type(generation) is int and type(paused) is int
        intent = cls(
            RepositoryId(_bytes(row[2], 32, 32)),
            WorkspaceId(_bytes(row[3], 16, 16)),
            RestoreOperationId(_bytes(row[4], 16, 16)),
            generation,
            StagedPlanId(_bytes(row[6], 32, 32)),
            paused,
            _bytes(row[9], 32, 32),
            SnapshotId(_bytes(row[10], 32, 32)),
            SnapshotId(_bytes(row[11], 32, 32)),
            tuple(_bytes(value, 32, 32) for value in _array(row[15])),
            _bytes(row[16], 16, 16),
        )
        require(
            intent.encode() == raw, Code.INVALID_CONTENT, "invalid Recovery encoding"
        )
        return intent


@dataclass(frozen=True)
class RecoveryConfirmation:
    operation: RestoreOperationId
    generation: int
    intent: RecoveryIntentId
    nonce: bytes

    def __post_init__(self) -> None:
        require(
            type(self.operation) is RestoreOperationId
            and type(self.generation) is int
            and 1 <= self.generation <= MAX_SERIAL
            and type(self.intent) is RecoveryIntentId,
            Code.INVALID_CONTENT,
            "invalid Recovery confirmation scope",
        )
        _bytes(self.nonce, 16, 16)

    def encode(self, repository: RepositoryId, space: WorkspaceId) -> bytes:
        return _encode(
            [
                6,
                1,
                repository.raw,
                space.raw,
                self.operation.raw,
                self.generation,
                self.intent.raw,
                self.nonce,
                0,
            ]
        )
