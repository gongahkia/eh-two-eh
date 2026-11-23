"""Independent canonical and negative vectors for a copy-out Plan."""

import hashlib
from dataclasses import replace

import pytest
from yeokcham import codec
from yeokcham.attachment_control import (
    AttachmentBinding,
    AttachmentClaimId,
    AttachmentSealId,
    NativeKey,
)
from yeokcham.copy_out_plan import CopyOutPlan, CopyOutPlanId
from yeokcham.errors import Code, ContentError
from yeokcham.identities import CaptureId, RepositoryId, SnapshotId, WorkspaceId

SPACE = WorkspaceId(b"s" * 16)
HOME = NativeKey(b"b" * 16, b"m" * 8, 7, 8, 2, b"h" * 20)
PARENT = replace(HOME, handle=b"p" * 20)
STORE = replace(HOME, handle=b"q" * 20)
FIELDS = {
    "repository": RepositoryId(b"r" * 32),
    "target": CaptureId(SPACE, 3),
    "target_state": SnapshotId(b"t" * 32),
    "parent": AttachmentBinding((b"p",), (HOME, PARENT)),
    "leaf": b"\xff",
    "store_root": STORE,
    "source_attachment": (AttachmentClaimId(b"c" * 32), AttachmentSealId(b"a" * 32)),
}


def test_exact_plan_bytes_and_identity():
    plan = CopyOutPlan(**FIELDS)
    key_prefix = "880050" + "62" * 16 + "48" + "6d" * 8 + "070802184d54"
    wire = bytes.fromhex(
        "8a76"
        + b"yeokcham-copy-out-plan".hex()
        + "015820"
        + "72" * 32
        + "50"
        + "73" * 16
        + "035820"
        + "74" * 32
        + "8281417082"
        + key_prefix
        + "68" * 20
        + key_prefix
        + "70" * 20
        + "41ff"
        + key_prefix
        + "71" * 20
        + "825820"
        + "63" * 32
        + "5820"
        + "61" * 32
    )
    assert plan.destination == b"/home/p/\xff"
    assert plan.encode() == wire
    assert CopyOutPlan.decode(wire) == plan
    assert plan.identity == CopyOutPlanId(
        hashlib.sha256(b"yeokcham/copy-out-plan/v1\0" + wire).digest()
    )
    detached = replace(plan, source_attachment=None)
    assert detached.encode()[-1] == 0xF6
    assert CopyOutPlan.decode(detached.encode()) == detached


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("target", CaptureId(SPACE, 2**63 - 1)),
        ("leaf", b".git"),
        ("leaf", b".yeokcham-v2"),
        ("leaf", b".."),
        ("leaf", b"part/leaf"),
        ("parent", AttachmentBinding((b"p",), (HOME, HOME))),
        ("parent", AttachmentBinding((b"q" * 255,) * 16, (HOME,) * 17)),
        ("store_root", replace(STORE, boot=b"x" * 16)),
        ("store_root", PARENT),
        ("source_attachment", (AttachmentClaimId(b"c" * 32), SnapshotId(b"x" * 32))),
    ],
)
def test_refuses_unrepresentable_plan(field, value):
    with pytest.raises(ContentError):
        CopyOutPlan(**(FIELDS | {field: value}))


@pytest.mark.parametrize(
    ("index", "value", "code"),
    [
        (0, b"yeokcham-copy-out-plan", Code.UNSUPPORTED),
        (1, True, Code.UNSUPPORTED),
        (4, True, Code.INVALID_CONTENT),
        (9, [b"c" * 32], Code.INVALID_ENCODING),
    ],
)
def test_refuses_other_controls_versions_and_scalar_types(index, value, code):
    fields = codec.decode(CopyOutPlan(**FIELDS).encode())
    fields[index] = value
    with pytest.raises(ContentError) as invalid:
        CopyOutPlan.decode(codec.encode(fields))
    assert invalid.value.code is code
