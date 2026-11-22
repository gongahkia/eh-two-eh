import hashlib

import pytest
from yeokcham import codec
from yeokcham.errors import ContentError
from yeokcham.identities import SnapshotId
from yeokcham.restore_materialized_control import materialized_proof
from yeokcham.restore_operation_progress import RestoreOperationId
from yeokcham.restore_staged_plan import StagedPlanId


def test_materialized_wire_references_exact_plan_observation_and_pair_order():
    operation = RestoreOperationId(b"o" * 16)
    plan = StagedPlanId(b"p" * 32)
    target, retained = SnapshotId(b"t" * 32), SnapshotId(b"r" * 32)
    observation = b"whole attached target survey"
    pair_digests = (b"z" * 32, b"a" * 32)
    receipt = materialized_proof(
        operation, plan, target, retained, 3, 6, observation, pair_digests
    )
    digest = hashlib.sha256(b"yeokcham/observation/v2\0" + observation).digest()
    assert codec.decode(receipt.wire) == [
        4,
        1,
        operation.raw,
        0,
        plan.raw,
        3,
        6,
        target.raw,
        digest,
        list(pair_digests),
    ]
    assert receipt.retained_state == retained
    assert (
        receipt.digest
        == hashlib.sha256(b"yeokcham/restore-materialized/v1\0" + receipt.wire).digest()
    )


@pytest.mark.parametrize(
    ("first", "last", "pairs"),
    [(7, 6, ()), (1, 2, (b"d" * 32, b"d" * 32)), (1, 2, (b"short",))],
)
def test_materialized_wire_refuses_wrong_intervals_or_pair_digests(first, last, pairs):
    with pytest.raises(ContentError):
        materialized_proof(
            RestoreOperationId(b"o" * 16),
            StagedPlanId(b"p" * 32),
            SnapshotId(b"t" * 32),
            SnapshotId(b"r" * 32),
            first,
            last,
            b"survey",
            pairs,
        )
