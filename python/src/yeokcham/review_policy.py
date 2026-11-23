"""Evaluate strict-freshness review decisions after signature and scope admission."""

from collections import defaultdict
from dataclasses import dataclass
from enum import StrEnum

from .errors import Code, ContentError, require
from .identities import Identity, RecordId


class PrincipalId(Identity):
    pass


class DecisionKind(StrEnum):
    APPROVE = "approve"
    WITHDRAW = "withdraw"
    BLOCK = "block"
    CLEAR = "clear"


@dataclass(frozen=True)
class ReviewSubject:
    request: RecordId
    version: RecordId
    context: Identity
    authors: frozenset[PrincipalId]


@dataclass(frozen=True)
class ReviewDecision:
    identity: RecordId
    subject: ReviewSubject
    principal: PrincipalId
    serial: int
    parents: tuple[RecordId, ...]
    kind: DecisionKind
    clears: RecordId | None = None


@dataclass(frozen=True)
class ReviewAssessment:
    required: int
    approved_by: tuple[PrincipalId, ...]
    blockers: tuple[RecordId, ...]
    conflicting_reviewers: tuple[PrincipalId, ...]

    @property
    def eligible(self) -> bool:
        return self.required == 0 or (
            not self.blockers and len(self.approved_by) >= self.required
        )


def assess_reviews(
    *,
    current: ReviewSubject,
    required_counts: tuple[int, ...],
    members: frozenset[PrincipalId],
    decisions: tuple[ReviewDecision, ...],
) -> ReviewAssessment:
    """Use only verified review facts, current principals and maximal policies."""
    require(
        1 <= len(required_counts) <= 128
        and all(type(n) is int and 0 <= n <= 256 for n in required_counts),
        Code.INVALID_CONTENT,
        "exact review policy heads required",
    )
    require(len(decisions) <= 8192, Code.RESOURCE_LIMIT, "review decision budget")
    by_id = {}
    for decision in decisions:
        require(
            decision.subject.request == current.request
            and type(decision.serial) is int
            and decision.serial >= 0
            and type(decision.principal) is PrincipalId
            and type(decision.kind) is DecisionKind
            and decision.identity not in by_id
            and len(decision.parents) <= 128
            and len(set(decision.parents)) == len(decision.parents),
            Code.INVALID_CONTENT,
            "invalid review decision scope",
        )
        by_id[decision.identity] = decision
    heads = set(by_id)
    blockers = {
        event.identity for event in decisions if event.kind is DecisionKind.BLOCK
    }
    for event in decisions:
        for parent_id in event.parents:
            parent = by_id.get(parent_id)
            if parent is None:
                raise ContentError(Code.UNAVAILABLE, "missing causal review decision")
            require(
                parent.principal == event.principal and parent.serial < event.serial,
                Code.INVALID_CONTENT,
                "invalid reviewer predecessor",
            )
            heads.discard(parent_id)
        if event.kind is DecisionKind.CLEAR:
            target = event.clears
            require(
                target is not None
                and target in event.parents
                and by_id[target].kind is DecisionKind.BLOCK,
                Code.INVALID_CONTENT,
                "review clearance needs an exact blocker parent",
            )
            assert target is not None
            blockers.discard(target)
        else:
            require(
                event.clears is None,
                Code.INVALID_CONTENT,
                "unexpected blocker clearance",
            )

    by_reviewer: dict[PrincipalId, list[ReviewDecision]] = defaultdict(list)
    for identity in heads:
        decision = by_id[identity]
        by_reviewer[decision.principal].append(decision)
    approvals = []
    conflicts = []
    for reviewer, events in by_reviewer.items():
        if len({(event.kind, event.subject, event.clears) for event in events}) != 1:
            conflicts.append(reviewer)
        elif (
            reviewer in members
            and reviewer not in current.authors
            and events[0].kind is DecisionKind.APPROVE
            and events[0].subject == current
        ):
            approvals.append(reviewer)
    return ReviewAssessment(
        max(required_counts),
        tuple(sorted(approvals, key=lambda item: item.raw)),
        tuple(sorted(blockers, key=lambda item: item.raw)),
        tuple(sorted(conflicts, key=lambda item: item.raw)),
    )
