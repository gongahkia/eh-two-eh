"""Typed progress for restore preparation."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from .errors import Code, ContentError, require
from .identities import Identity

MAX_SERIAL = 2**63 - 1


class RestoreOperationId(Identity):
    size = 16


class OperationPhase(StrEnum):
    PENDING_PREPARATION = "pending-preparation"
    PAUSED = "paused"
    PREPARED = "prepared"
    APPLYING = "applying"


class OperationAction(StrEnum):
    START = "start"
    PAUSE = "pause"
    RETRY = "retry"
    PREPARE = "prepare"
    APPLY = "apply"
    APPLY_ACK = "apply-ack"
    APPLY_PAUSE = "apply-pause"
    APPLY_RESUME = "apply-resume"


class PauseReason(StrEnum):
    REQUESTED = "requested"
    SPACE_CHANGED = "space-changed"
    ATTACHMENT_UNAVAILABLE = "attachment-unavailable"
    STATE_UNAVAILABLE = "state-unavailable"
    STATE_INVALID = "state-invalid"
    STATE_UNVERIFIED = "state-unverified"
    STAGE_UNVERIFIED = "stage-unverified"
    PAIR_UNVERIFIED = "pair-unverified"
    DURABILITY_UNVERIFIED = "durability-unverified"


@dataclass(frozen=True)
class OperationProgress:
    serial: int
    action: OperationAction
    phase: OperationPhase
    reason: PauseReason | None = None

    def __post_init__(self) -> None:
        require(
            type(self.serial) is int
            and 0 <= self.serial <= MAX_SERIAL
            and type(self.action) is OperationAction
            and type(self.phase) is OperationPhase
            and (self.reason is None or type(self.reason) is PauseReason),
            Code.INVALID_CONTENT,
            "invalid restore operation event fields",
        )
        require(
            (self.serial == 0) == (self.action is OperationAction.START)
            and (self.phase is OperationPhase.PAUSED) == (self.reason is not None)
            and (self.action is OperationAction.PAUSE)
            == (self.reason is PauseReason.REQUESTED)
            and (self.action is not OperationAction.START or self.reason is None),
            Code.INVALID_CONTENT,
            "inconsistent restore operation event",
        )
        require(
            (self.action is OperationAction.PREPARE)
            == (self.phase is OperationPhase.PREPARED)
            and self.reason is not PauseReason.STAGE_UNVERIFIED,
            Code.INVALID_CONTENT,
            "inconsistent Prepared event",
        )
        require(
            (self.phase is OperationPhase.APPLYING)
            == (
                self.action
                in (
                    OperationAction.APPLY,
                    OperationAction.APPLY_ACK,
                    OperationAction.APPLY_RESUME,
                )
            )
            and (self.action is OperationAction.APPLY_PAUSE)
            == (
                self.reason
                in (PauseReason.PAIR_UNVERIFIED, PauseReason.DURABILITY_UNVERIFIED)
            ),
            Code.INVALID_CONTENT,
            "inconsistent Applying event",
        )

    def projection(self) -> tuple[int, str, str, str | None]:
        return (
            self.serial,
            self.action.value,
            self.phase.value,
            None if self.reason is None else self.reason.value,
        )

    @classmethod
    def from_row(cls, serial: int, action: str, phase: str, reason: str | None) -> Self:
        try:
            return cls(
                serial,
                OperationAction(action),
                OperationPhase(phase),
                None if reason is None else PauseReason(reason),
            )
        except ValueError as error:
            raise ContentError(
                Code.INVALID_CONTENT, "unsupported restore operation event"
            ) from error
