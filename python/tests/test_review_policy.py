"""Exercise exact review coverage and causal safety before acceptance."""

from dataclasses import replace

import pytest
from yeokcham.errors import ContentError
from yeokcham.identities import Identity, RecordId
from yeokcham.review_policy import (
    DecisionKind,
    PrincipalId,
    ReviewDecision,
    ReviewSubject,
    assess_reviews,
)

WRITER = PrincipalId(b"a" * 32)
REVIEWER = PrincipalId(b"b" * 32)
LATER = PrincipalId(b"c" * 32)
SUBMISSION = ReviewSubject(
    RecordId(b"r" * 32),
    RecordId(b"v" * 32),
    Identity(b"c" * 32),
    frozenset({WRITER}),
)


def decision(
    number, kind, *, principal=REVIEWER, subject=SUBMISSION, parents=(), clears=None
):
    return ReviewDecision(
        RecordId(bytes([number]) * 32),
        subject,
        principal,
        number,
        tuple(parent.identity for parent in parents),
        kind,
        None if clears is None else clears.identity,
    )


def review(*events, counts=(0, 1), members=frozenset({WRITER, REVIEWER, LATER})):
    return assess_reviews(
        current=SUBMISSION, required_counts=counts, members=members, decisions=events
    )


def test_exact_review_coverage_withdrawal_and_independent_principals():
    self_review = decision(1, DecisionKind.APPROVE, principal=WRITER)
    signed = decision(2, DecisionKind.APPROVE)
    assessment = review(self_review, signed)
    assert assessment.eligible and assessment.approved_by == (REVIEWER,)
    assert not review(self_review, signed, counts=(2, 1)).eligible
    assert not review(signed, members=frozenset({WRITER})).eligible
    assert not review(
        replace(signed, subject=replace(SUBMISSION, context=Identity(b"h" * 32)))
    ).eligible
    withdrawn = decision(3, DecisionKind.WITHDRAW, parents=(signed,))
    assert not review(signed, withdrawn).eligible
    assert review(signed, withdrawn, counts=(0,)).eligible
    competing = decision(4, DecisionKind.APPROVE, parents=(signed,))
    unresolved = review(competing, signed, withdrawn)
    assert not unresolved.eligible
    assert unresolved.conflicting_reviewers == (REVIEWER,)


def test_blocker_survives_later_work_until_exact_clearance():
    block = decision(
        1, DecisionKind.BLOCK, subject=replace(SUBMISSION, version=RecordId(b"o" * 32))
    )
    approved = decision(2, DecisionKind.APPROVE, principal=LATER)
    later = decision(3, DecisionKind.APPROVE, parents=(block,))
    assert not review(block, approved, later).eligible
    clear = decision(4, DecisionKind.CLEAR, parents=(later, block), clears=block)
    assert review(clear, later, approved, block).eligible
    with pytest.raises(ContentError, match="exact blocker"):
        review(block, later, replace(clear, clears=approved.identity))
    with pytest.raises(ContentError, match="missing causal"):
        review(clear, later)
