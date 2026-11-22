"""Independent vectors for the durable, pre-executable restore intent."""

import hashlib
from dataclasses import replace

import pytest
from yeokcham import codec
from yeokcham.errors import Code, ContentError
from yeokcham.identities import CaptureId, RepositoryId, SnapshotId, WorkspaceId
from yeokcham.restore_plan_intent import RestorePlanIntent, RestorePlanIntentId

SPACE = WorkspaceId(b"s" * 16)
INTENT = {
    "repository": RepositoryId(b"r" * 32),
    "attachment_claim": b"c" * 32,
    "attachment_seal": b"m" * 32,
    "attachment_token": b"a" * 16,
    "version": 4,
    "source": CaptureId(SPACE, 3),
    "source_state": SnapshotId(b"b" * 32),
    "next_sequence": 4,
    "target": CaptureId(SPACE, 1),
    "target_state": SnapshotId(b"t" * 32),
}


def test_exact_intent_bytes_and_separate_identity():
    intent = RestorePlanIntent(**INTENT)
    wire = bytes.fromhex(
        "8d0d015820"
        + "72" * 32
        + "50"
        + "73" * 16
        + "5820"
        + "63" * 32
        + "5820"
        + "6d" * 32
        + "50"
        + "61" * 16
        + "04035820"
        + "62" * 32
        + "04015820"
        + "74" * 32
    )
    assert intent.encode() == wire
    assert RestorePlanIntent.decode(wire) == intent
    assert intent.identity == RestorePlanIntentId(
        hashlib.sha256(b"yeokcham/restore-plan-intent/v1\0" + wire).digest()
    )
    assert replace(intent, next_sequence=None).encode() != wire
    exhausted = replace(intent, next_sequence=None)
    assert RestorePlanIntent.decode(exhausted.encode()) == exhausted


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("attachment_claim", b"c" * 31),
        ("attachment_seal", b""),
        ("attachment_token", b"t" * 32),
        ("target", CaptureId(WorkspaceId(b"x" * 16), 1)),
        ("target", CaptureId(SPACE, 2**63 - 1)),
        ("version", True),
        ("next_sequence", 2**63 - 1),
    ],
)
def test_rejects_unrepresentable_intent(field, value):
    with pytest.raises(ContentError) as invalid:
        RestorePlanIntent(**(INTENT | {field: value}))
    assert invalid.value.code is Code.INVALID_CONTENT


@pytest.mark.parametrize(
    ("offset", "value", "code"),
    [
        (0, 0, Code.UNSUPPORTED),
        (1, 2, Code.UNSUPPORTED),
        (7, True, Code.INVALID_CONTENT),
    ],
)
def test_decoder_refuses_other_controls_versions_and_scalar_types(offset, value, code):
    fields = codec.decode(RestorePlanIntent(**INTENT).encode())
    fields[offset] = value
    with pytest.raises(ContentError) as invalid:
        RestorePlanIntent.decode(codec.encode(fields))
    assert invalid.value.code is code
