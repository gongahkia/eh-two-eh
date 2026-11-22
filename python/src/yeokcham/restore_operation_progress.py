"""Typed progress for the restore lifecycle."""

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
    MATERIALIZED = "materialized"
    COMMITTED = "committed"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    RECOVERY = "recovery"


class OperationAction(StrEnum):
    START = "start"
    PAUSE = "pause"
    RETRY = "retry"
    PREPARE = "prepare"
    APPLY = "apply"
    APPLY_ACK = "apply-ack"
    APPLY_PAUSE = "apply-pause"
    APPLY_RESUME = "apply-resume"
    MATERIALIZE = "materialize"
    MATERIALIZE_PAUSE = "materialize-pause"
    MATERIALIZE_RESUME = "materialize-resume"
    COMMIT = "commit"
    COMMIT_PAUSE = "commit-pause"
    COMMIT_RESUME = "commit-resume"
    COMPLETE = "complete"
    COMPLETE_PAUSE = "complete-pause"
    COMPLETE_RESUME = "complete-resume"
    CANCEL = "cancel"
    CANCEL_PAUSE = "cancel-pause"
    CANCEL_RESUME = "cancel-resume"
    RECOVER = "recover"
    RECOVER_SAFETY = "recover-safety"
    RECOVERY_SAFETY_READY = "recovery-safety-ready"
    RECOVERY_SAFETY_ACK = "recovery-safety-ack"
    RECOVERY_SAFETY_PAUSE = "recovery-safety-pause"
    RECOVERY_SAFETY_RESUME = "recovery-safety-resume"
    RECOVERY_SAFETY_MATERIALIZE = "recovery-safety-materialize"
    RECOVERY_SAFETY_MATERIALIZE_PAUSE = "recovery-safety-materialize-pause"
    RECOVERY_SAFETY_MATERIALIZE_RESUME = "recovery-safety-materialize-resume"
    RECOVERY_SAFETY_COMMIT = "recovery-safety-commit"
    RECOVERY_SAFETY_COMMIT_PAUSE = "recovery-safety-commit-pause"
    RECOVERY_SAFETY_COMMIT_RESUME = "recovery-safety-commit-resume"
    RECOVERY_SAFETY_COMPLETE = "recovery-safety-complete"
    RECOVERY_SAFETY_COMPLETE_PAUSE = "recovery-safety-complete-pause"
    RECOVERY_SAFETY_COMPLETE_RESUME = "recovery-safety-complete-resume"
    RECOVERY_PAUSE = "recovery-pause"
    RECOVERY_MATERIALIZE = "recovery-materialize"
    RECOVERY_MATERIALIZE_PAUSE = "recovery-materialize-pause"
    RECOVERY_MATERIALIZE_RESUME = "recovery-materialize-resume"
    RECOVERY_COMMIT = "recovery-commit"
    RECOVERY_COMMIT_PAUSE = "recovery-commit-pause"
    RECOVERY_COMMIT_RESUME = "recovery-commit-resume"
    RECOVERY_COMPLETE = "recovery-complete"
    RECOVERY_COMPLETE_PAUSE = "recovery-complete-pause"
    RECOVERY_COMPLETE_RESUME = "recovery-complete-resume"


_RECOVERY_ACTIONS = (
    OperationAction.RECOVER,
    OperationAction.RECOVER_SAFETY,
    OperationAction.RECOVERY_SAFETY_READY,
    OperationAction.RECOVERY_SAFETY_ACK,
    OperationAction.RECOVERY_SAFETY_PAUSE,
    OperationAction.RECOVERY_SAFETY_RESUME,
    OperationAction.RECOVERY_SAFETY_MATERIALIZE,
    OperationAction.RECOVERY_SAFETY_MATERIALIZE_PAUSE,
    OperationAction.RECOVERY_SAFETY_MATERIALIZE_RESUME,
    OperationAction.RECOVERY_SAFETY_COMMIT,
    OperationAction.RECOVERY_SAFETY_COMMIT_PAUSE,
    OperationAction.RECOVERY_SAFETY_COMMIT_RESUME,
    OperationAction.RECOVERY_SAFETY_COMPLETE,
    OperationAction.RECOVERY_SAFETY_COMPLETE_PAUSE,
    OperationAction.RECOVERY_SAFETY_COMPLETE_RESUME,
    OperationAction.RECOVERY_PAUSE,
    OperationAction.RECOVERY_MATERIALIZE,
    OperationAction.RECOVERY_MATERIALIZE_PAUSE,
    OperationAction.RECOVERY_MATERIALIZE_RESUME,
    OperationAction.RECOVERY_COMMIT,
    OperationAction.RECOVERY_COMMIT_PAUSE,
    OperationAction.RECOVERY_COMMIT_RESUME,
    OperationAction.RECOVERY_COMPLETE,
    OperationAction.RECOVERY_COMPLETE_PAUSE,
    OperationAction.RECOVERY_COMPLETE_RESUME,
)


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
    TARGET_UNVERIFIED = "target-unverified"
    RETENTION_UNVERIFIED = "retention-unverified"
    EVIDENCE_UNAVAILABLE = "evidence-unavailable"
    CANCEL_REQUESTED = "cancel-requested"
    RECOVERY_REQUESTED = "recovery-requested"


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
            (self.action in (OperationAction.PREPARE, OperationAction.CANCEL_RESUME))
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
                    OperationAction.MATERIALIZE_RESUME,
                )
            ),
            Code.INVALID_CONTENT,
            "inconsistent Applying event",
        )
        materialization_reasons = (
            PauseReason.TARGET_UNVERIFIED,
            PauseReason.RETENTION_UNVERIFIED,
            PauseReason.EVIDENCE_UNAVAILABLE,
        )
        require(
            (
                self.action
                in (
                    OperationAction.MATERIALIZE,
                    OperationAction.COMMIT_RESUME,
                    OperationAction.RECOVERY_MATERIALIZE,
                    OperationAction.RECOVERY_SAFETY_MATERIALIZE,
                    OperationAction.RECOVERY_SAFETY_COMMIT_RESUME,
                    OperationAction.RECOVERY_COMMIT_RESUME,
                )
            )
            == (self.phase is OperationPhase.MATERIALIZED),
            Code.INVALID_CONTENT,
            "inconsistent Materialized event",
        )
        require(
            (
                self.action
                in (
                    OperationAction.COMMIT,
                    OperationAction.COMPLETE_RESUME,
                    OperationAction.RECOVERY_COMMIT,
                    OperationAction.RECOVERY_SAFETY_COMMIT,
                    OperationAction.RECOVERY_SAFETY_COMPLETE_RESUME,
                    OperationAction.RECOVERY_COMPLETE_RESUME,
                )
            )
            == (self.phase is OperationPhase.COMMITTED),
            Code.INVALID_CONTENT,
            "inconsistent Committed event",
        )
        require(
            (
                self.action
                in (
                    OperationAction.COMPLETE,
                    OperationAction.RECOVERY_COMPLETE,
                    OperationAction.RECOVERY_SAFETY_COMPLETE,
                )
            )
            == (self.phase is OperationPhase.COMPLETED),
            Code.INVALID_CONTENT,
            "inconsistent Completed event",
        )
        require(
            (self.action is OperationAction.CANCEL)
            == (self.phase is OperationPhase.CANCELLED),
            Code.INVALID_CONTENT,
            "inconsistent Cancelled event",
        )
        require(
            (
                self.action
                in (
                    OperationAction.RECOVER,
                    OperationAction.RECOVER_SAFETY,
                    OperationAction.RECOVERY_SAFETY_READY,
                    OperationAction.RECOVERY_SAFETY_ACK,
                    OperationAction.RECOVERY_SAFETY_RESUME,
                    OperationAction.RECOVERY_MATERIALIZE_RESUME,
                    OperationAction.RECOVERY_SAFETY_MATERIALIZE_RESUME,
                )
            )
            == (self.phase is OperationPhase.RECOVERY)
            and (self.action is OperationAction.RECOVERY_PAUSE)
            == (self.reason is PauseReason.RECOVERY_REQUESTED),
            Code.INVALID_CONTENT,
            "inconsistent Recovery event",
        )
        if self.action is OperationAction.RECOVERY_SAFETY_PAUSE:
            valid = self.reason in (
                PauseReason.PAIR_UNVERIFIED,
                PauseReason.DURABILITY_UNVERIFIED,
            )
        elif self.action is OperationAction.APPLY_PAUSE:
            valid = self.reason in (
                PauseReason.PAIR_UNVERIFIED,
                PauseReason.DURABILITY_UNVERIFIED,
                PauseReason.CANCEL_REQUESTED,
            )
        elif self.action in (
            OperationAction.MATERIALIZE_PAUSE,
            OperationAction.RECOVERY_MATERIALIZE_PAUSE,
            OperationAction.RECOVERY_SAFETY_MATERIALIZE_PAUSE,
        ):
            valid = self.reason in (
                *materialization_reasons,
                PauseReason.DURABILITY_UNVERIFIED,
                PauseReason.SPACE_CHANGED,
            )
        elif self.action in (
            OperationAction.RECOVERY_COMMIT_PAUSE,
            OperationAction.RECOVERY_SAFETY_COMMIT_PAUSE,
        ):
            valid = self.reason in (
                PauseReason.EVIDENCE_UNAVAILABLE,
                PauseReason.DURABILITY_UNVERIFIED,
                PauseReason.SPACE_CHANGED,
            )
        elif self.action in (
            OperationAction.RECOVERY_COMPLETE_PAUSE,
            OperationAction.RECOVERY_SAFETY_COMPLETE_PAUSE,
        ):
            valid = self.reason in (
                PauseReason.RETENTION_UNVERIFIED,
                PauseReason.EVIDENCE_UNAVAILABLE,
                PauseReason.DURABILITY_UNVERIFIED,
                PauseReason.SPACE_CHANGED,
            )
        elif self.action in (
            OperationAction.COMMIT_PAUSE,
            OperationAction.COMPLETE_PAUSE,
        ):
            valid = self.reason in (
                PauseReason.EVIDENCE_UNAVAILABLE,
                PauseReason.DURABILITY_UNVERIFIED,
                PauseReason.SPACE_CHANGED,
                PauseReason.CANCEL_REQUESTED,
            ) or (
                self.action is OperationAction.COMPLETE_PAUSE
                and self.reason is PauseReason.RETENTION_UNVERIFIED
            )
        elif self.action is OperationAction.CANCEL_PAUSE:
            valid = self.reason in (
                PauseReason.PAIR_UNVERIFIED,
                PauseReason.EVIDENCE_UNAVAILABLE,
                PauseReason.DURABILITY_UNVERIFIED,
                PauseReason.SPACE_CHANGED,
            )
        else:
            valid = self.reason not in (
                *materialization_reasons,
                PauseReason.PAIR_UNVERIFIED,
                PauseReason.DURABILITY_UNVERIFIED,
                PauseReason.CANCEL_REQUESTED,
            )
        require(valid, Code.INVALID_CONTENT, "invalid restore verification reason")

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
