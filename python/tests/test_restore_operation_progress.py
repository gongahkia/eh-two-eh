import pytest
from yeokcham.errors import Code, ContentError
from yeokcham.restore_operation_progress import (
    MAX_SERIAL,
    OperationAction,
    OperationPhase,
    OperationProgress,
    PauseReason,
)


@pytest.mark.parametrize(
    ("row", "phase", "reason"),
    [
        (
            (0, "start", "pending-preparation", None),
            OperationPhase.PENDING_PREPARATION,
            None,
        ),
        (
            (1, "pause", "paused", "requested"),
            OperationPhase.PAUSED,
            PauseReason.REQUESTED,
        ),
        (
            (2, "retry", "pending-preparation", None),
            OperationPhase.PENDING_PREPARATION,
            None,
        ),
        (
            (MAX_SERIAL, "retry", "paused", "space-changed"),
            OperationPhase.PAUSED,
            PauseReason.SPACE_CHANGED,
        ),
    ],
)
def test_exact_progress_projection(row, phase, reason):
    event = OperationProgress.from_row(*row)
    assert event.serial == row[0]
    assert event.action is OperationAction(row[1])
    assert event.phase is phase
    assert event.reason is reason
    assert event.projection() == row


@pytest.mark.parametrize(
    "row",
    [
        (0, "retry", "pending-preparation", None),
        (1, "start", "pending-preparation", None),
        (2, "pause", "paused", None),
        (2, "pause", "paused", "attachment-unavailable"),
        (2, "retry", "paused", "requested"),
        (2, "retry", "pending-preparation", "space-changed"),
        (2, "retry", "prepared", None),
        (2, "retry", "paused", "unknown"),
        (True, "retry", "pending-preparation", None),
        (MAX_SERIAL + 1, "retry", "pending-preparation", None),
    ],
)
def test_progress_refuses_invalid_transitions_or_unqualified_phases(row):
    with pytest.raises(ContentError) as refusal:
        OperationProgress.from_row(*row)
    assert refusal.value.code is Code.INVALID_CONTENT
