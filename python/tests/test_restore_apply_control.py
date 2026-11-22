import hashlib
from dataclasses import replace

import pytest
from yeokcham import codec
from yeokcham.attachment_control import NativeKey
from yeokcham.errors import ContentError
from yeokcham.identities import RepositoryId, SnapshotId, WorkspaceId
from yeokcham.restore_apply_control import (
    ActionKind,
    RestoreConfirmation,
    decode_action,
    post_pair,
)
from yeokcham.restore_operation_progress import RestoreOperationId
from yeokcham.restore_staged_plan import StagedPlanId, StagedRestore

OP = RestoreOperationId(b"o" * 16)
PLAN = StagedPlanId(b"p" * 32)
NONCE = b"n" * 16
DIR = NativeKey(b"b" * 16, b"m" * 8, 0, 40, 2, b"d" * 20)
OLD = NativeKey(b"b" * 16, b"m" * 8, 0, 40, 1, b"o" * 20)
NEW = NativeKey(b"b" * 16, b"m" * 8, 0, 40, 0, b"f" * 20)


def action_wire():
    return [
        1,
        1,
        OP.raw,
        0,
        0,
        [b"work", b"report"],
        DIR.value(),
        [OLD.value(), 2, b"x" * 32],
        [NEW.value(), 0, b"y" * 32],
        [DIR.value(), b"0"],
        [DIR.value(), b"0"],
        1,
        3,
    ]


def staged(value):
    return StagedRestore(
        PLAN, b"checkpoint", 0, DIR, NONCE, b"", (codec.encode(value),), b""
    )


def test_confirmation_contains_exact_plan_nonce_and_scope():
    confirmation = RestoreConfirmation(OP, PLAN, NONCE)
    assert codec.decode(
        confirmation.encode(RepositoryId(b"r" * 32), WorkspaceId(b"s" * 16))
    ) == [
        6,
        1,
        b"r" * 32,
        b"s" * 16,
        OP.raw,
        0,
        PLAN.raw,
        NONCE,
        0,
    ]
    with pytest.raises(ContentError):
        replace(confirmation, nonce=b"other")


def test_post_exchange_reports_consumed_stage_and_exact_retained_original():
    value = action_wire()
    action = decode_action(staged(value), OP, 0)
    assert action.kind is ActionKind.EXCHANGE
    observed = b"canonical observation bytes"
    result = post_pair(OP, action, 4, SnapshotId(b"s" * 32), observed)
    digest = hashlib.sha256(b"yeokcham/observation/v2\0" + observed).digest()
    assert codec.decode(result.wire) == [
        3,
        1,
        OP.raw,
        0,
        4,
        0,
        digest,
        1,
        [1, value[8]],
        [0],
        [1, value[7]],
        3,
        None,
    ]


@pytest.mark.parametrize(
    ("index", "replacement"),
    [(3, 1), (5, [b"..", b"file"]), (9, [DIR.value(), b"another"]), (11, 2), (12, 1)],
)
def test_action_refuses_changed_scope_slot_direction_or_flush(index, replacement):
    value = action_wire()
    value[index] = replacement
    with pytest.raises(ContentError):
        decode_action(staged(value), OP, 0)
