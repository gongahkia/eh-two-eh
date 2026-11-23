"""Independent vectors for the exact role-zero copy-out locator."""

from dataclasses import replace

import pytest
from yeokcham import codec
from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.copy_out_stage_control import (
    CopyOutClaim,
    CopyOutClaimToken,
    CopyOutOperationId,
)
from yeokcham.errors import Code, ContentError
from yeokcham.identities import RepositoryId, SnapshotId

CLAIM = CopyOutClaim(
    RepositoryId(b"r" * 32),
    CopyOutOperationId(b"o" * 16),
    CopyOutPlanId(b"p" * 32),
    SnapshotId(b"s" * 32),
    CopyOutClaimToken(b"t" * 16),
)


def test_exact_destination_claim_v1_role_zero_bytes():
    wire = bytes.fromhex(
        "88781a"
        + b"yeokcham-destination-claim".hex()
        + "015820"
        + "72" * 32
        + "50"
        + "6f" * 16
        + "5820"
        + "70" * 32
        + "5820"
        + "73" * 32
        + "50"
        + "74" * 16
        + "00"
    )
    assert CLAIM.encode() == wire
    assert CopyOutClaim.decode(wire) == CLAIM
    with pytest.raises(ContentError):
        replace(CLAIM, token=CopyOutOperationId(CLAIM.token.raw))


@pytest.mark.parametrize(
    ("index", "value", "error"),
    (
        (0, b"yeokcham-destination-claim", Code.UNSUPPORTED),
        (1, True, Code.UNSUPPORTED),
        (3, b"short", Code.INVALID_CONTENT),
        (7, 1, Code.UNSUPPORTED),
        (7, False, Code.UNSUPPORTED),
    ),
)
def test_claim_refuses_wrong_kind_version_width_and_role(index, value, error):
    fields = codec.decode(CLAIM.encode())
    fields[index] = value
    with pytest.raises(ContentError) as refused:
        CopyOutClaim.decode(codec.encode(fields))
    assert refused.value.code is error


def test_claim_refuses_trailing_fields_noncanonical_and_oversized_inputs():
    original = CLAIM.encode()
    fields = codec.decode(original)
    with pytest.raises(ContentError, match="array shape"):
        CopyOutClaim.decode(codec.encode([*fields, b"extra"]))
    with pytest.raises(ContentError):
        CopyOutClaim.decode(original[:-1] + b"\x18\x00")
    with pytest.raises(ContentError) as refused:
        CopyOutClaim.decode(original + bytes(512))
    assert refused.value.code is Code.RESOURCE_LIMIT
