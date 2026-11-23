"""Enforce current signed membership and review on reference acceptance."""

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import codec, content
from . import review_workflow_schema as schema
from .archive_workflow_store import ArchiveWorkflowStore
from .archive_workflow_store import _Metadata as _ArchiveMetadata
from .authority_bundle import EpochId
from .candidate_reference import SignedCandidate, VerifiedBasis
from .errors import Code, ContentError, require
from .identities import RecordId, RepositoryId
from .object_files import StoreError
from .reference_workflow_store import (
    _check_generation,
    _read_candidate,
    _ReviewGuard,
    _Trust,
)
from .review_policy import (
    DecisionKind,
    PrincipalId,
    ReviewDecision,
    ReviewSubject,
    assess_reviews,
)
from .review_reference import (
    _DECISION,
    ReviewRoster,
    ReviewStatement,
    verify_review_statement,
)
from .signing_provider import verify_ed25519

_POLICY = b"yeokcham/reference/workflow-review/v2\0"
_REQUEST = b"yeokcham/reference/workflow-review-request/v2\0"


class _Metadata(_ArchiveMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)


@dataclass(frozen=True)
class RequiredReview:
    parent: RecordId | None
    roster: ReviewRoster
    approvals: int

    def signing_bytes(self) -> bytes:
        self.roster.signing_bytes()
        require(
            type(self.approvals) is int and 0 <= self.approvals <= 256,
            Code.INVALID_CONTENT,
            "invalid required approval count",
        )
        return _POLICY + codec.encode(
            [
                2,
                None if self.parent is None else self.parent.raw,
                self.roster.repository.raw,
                self.roster.epoch.raw,
                self.approvals,
                [[key, principal.raw] for key, principal in self.roster.devices],
            ]
        )

    @property
    def identity(self) -> RecordId:
        return RecordId(hashlib.sha256(self.signing_bytes()).digest())

    @classmethod
    def parse(cls, raw: bytes) -> Self:
        require(raw.startswith(_POLICY), Code.UNSUPPORTED, "review policy domain")
        version, parent, repo, epoch, count, devices = content.array(
            codec.decode(
                raw[len(_POLICY) :], max_bytes=65536, max_items=1024, max_depth=4
            ),
            6,
        )
        if type(count) is not int or type(devices) is not list:
            raise ContentError(Code.INVALID_CONTENT, "review policy fields")
        roster = tuple(
            (content.reference(key), PrincipalId(content.reference(principal)))
            for key, principal in (content.array(row, 2) for row in devices)
        )
        result = cls(
            None if parent is None else RecordId(content.reference(parent)),
            ReviewRoster(
                RepositoryId(content.reference(repo)),
                EpochId(content.reference(epoch)),
                roster,
            ),
            count,
        )
        require(
            type(version) is int and version == 2 and result.signing_bytes() == raw,
            Code.NONCANONICAL,
            "review policy bytes",
        )
        return result


def _record_id(value: codec.Value) -> RecordId:
    return RecordId(content.reference(value))


def _statement(raw: bytes) -> ReviewStatement:
    require(raw.startswith(_DECISION), Code.UNSUPPORTED, "review statement domain")
    values = codec.decode(
        raw[len(_DECISION) :], max_bytes=32768, max_items=512, max_depth=4
    )
    (
        version,
        roster,
        device,
        request,
        candidate,
        context,
        authors,
        kind,
        serial,
        parents,
        clears,
    ) = content.array(values, 11)
    if (
        type(authors) is not list
        or type(parents) is not list
        or type(kind) is not str
        or type(serial) is not int
    ):
        raise ContentError(Code.INVALID_CONTENT, "review statement fields")
    if kind not in {item.value for item in DecisionKind}:
        raise ContentError(Code.INVALID_CONTENT, "review decision kind")
    subject = ReviewSubject(
        _record_id(request),
        _record_id(candidate),
        _record_id(context),
        frozenset(PrincipalId(content.reference(author)) for author in authors),
    )
    result = ReviewStatement(
        _record_id(roster),
        content.reference(device),
        subject,
        DecisionKind(kind),
        serial,
        tuple(_record_id(parent) for parent in parents),
        None if clears is None else _record_id(clears),
    )
    require(
        type(version) is int and version == 2 and result.signing_bytes() == raw,
        Code.NONCANONICAL,
        "review statement bytes",
    )
    return result


def _policy_row(db: sqlite3.Connection) -> tuple[int, bytes, bytes, bytes] | None:
    row = db.execute("""
        SELECT generation,id,wire,signature FROM workflow_policy ORDER BY generation DESC LIMIT 1
    """).fetchone()
    if row is None:
        return None
    generation, identity, wire, signature = row
    return generation, identity, wire, signature


def _version(db: sqlite3.Connection) -> int | None:
    value = db.execute("SELECT max(revision) FROM workflow_review").fetchone()[0]
    if value is not None and type(value) is not int:
        raise StoreError("InvalidStore", "review revision type")
    return value


def _verify(policy: RequiredReview, signature: bytes, trust: _Trust) -> None:
    require(
        policy.roster.repository == trust.bundle.repository
        and trust.bundle.heads == (policy.roster.epoch,),
        Code.UNAVAILABLE,
        "review membership must be pinned to the current authority epoch",
    )
    verify_ed25519(trust.bundle.trusted_root, policy.signing_bytes(), signature)


def _subject(
    current: VerifiedBasis, candidate: SignedCandidate, policy: RequiredReview
) -> ReviewSubject:
    require(
        candidate.intent.basis == current,
        Code.INTEGRITY,
        "review needs exact current accepted parent",
    )
    author = dict(policy.roster.devices).get(candidate.intent.author)
    require(
        author is not None or policy.approvals == 0,
        Code.UNAVAILABLE,
        "candidate author has no current review principal",
    )
    return ReviewSubject(
        RecordId(
            hashlib.sha256(
                _REQUEST
                + current.repository.raw
                + current.record.raw
                + candidate.identity.raw
            ).digest()
        ),
        candidate.identity,
        policy.identity,
        frozenset() if author is None else frozenset({author}),
    )


class ReviewWorkflowStore(ArchiveWorkflowStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_Metadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_Metadata.open(path, repository, timeout=timeout))

    def set_review_policy(self, policy: RequiredReview, signature: bytes) -> RecordId:
        store = self._metadata
        with store._reader():
            trust = self._trust()
            _verify(policy, signature, trust)
            with store._transaction("workflow-policy") as db:
                _check_generation(db, trust.generation)
                row = _policy_row(db)
                if row is not None and row[1:] == (
                    policy.identity.raw,
                    policy.signing_bytes(),
                    signature,
                ):
                    store._seal()
                    return policy.identity
                previous = None if row is None else RecordId(row[1])
                if previous != policy.parent:
                    raise StoreError("Stale", "review policy parent changed")
                db.execute(
                    "INSERT INTO workflow_policy VALUES(?,?,?,?)",
                    (
                        0 if row is None else row[0] + 1,
                        policy.identity.raw,
                        policy.signing_bytes(),
                        signature,
                    ),
                )
            return policy.identity

    def _policy(self, db: sqlite3.Connection, trust: _Trust) -> RequiredReview:
        row = _policy_row(db)
        require(
            row is not None, Code.UNAVAILABLE, "repository needs a signed review policy"
        )
        assert row is not None
        policy = RequiredReview.parse(row[2])
        require(policy.identity.raw == row[1], Code.INTEGRITY, "review policy identity")
        _verify(policy, row[3], trust)
        return policy

    def review_subject(self, candidate: RecordId) -> ReviewSubject:
        store = self._metadata
        with store._reader():
            current, trust = self.accepted(), self._trust()
            with store._connection(read_only=False) as db:
                return _subject(
                    current, _read_candidate(db, candidate), self._policy(db, trust)
                )

    def record_review(self, statement: ReviewStatement, signature: bytes) -> RecordId:
        store = self._metadata
        with store._reader():
            current, trust = self.accepted(), self._trust()
            with store._connection(read_only=False) as db:
                candidate = _read_candidate(db, statement.subject.version)
                policy = self._policy(db, trust)
                rows = self._decisions(db, statement.subject)
                guard = _ReviewGuard(policy.identity, _version(db))
            subject = _subject(current, candidate, policy)
            fact = verify_review_statement(
                statement, signature, verified_roster=policy.roster, expected=subject
            )
            if not any(previous[0] == fact.identity.raw for previous in rows):
                self._assessment(current, candidate, policy, trust, rows, pending=fact)
            with store._transaction("workflow-review") as db:
                _check_generation(db, trust.generation)
                self._check_review(db, guard)
                if db.execute("SELECT current FROM workflow_branch").fetchone() != (
                    current.record.raw,
                ):
                    raise StoreError("Stale", "review parent advanced")
                result = db.execute(
                    "SELECT wire,signature FROM workflow_review WHERE id=?",
                    (fact.identity.raw,),
                ).fetchone()
                if result is None:
                    db.execute(
                        "INSERT INTO workflow_review VALUES(?,?,?,?,?,?)",
                        (
                            0 if guard.serial is None else guard.serial + 1,
                            policy.identity.raw,
                            subject.request.raw,
                            fact.identity.raw,
                            statement.signing_bytes(),
                            signature,
                        ),
                    )
                elif result != (statement.signing_bytes(), signature):
                    raise StoreError(
                        "InvalidStore", "stored review identity has different bytes"
                    )
            return fact.identity

    @staticmethod
    def _decisions(
        db: sqlite3.Connection, subject: ReviewSubject
    ) -> tuple[tuple[bytes, bytes, bytes, bytes, bytes, bytes], ...]:
        rows = db.execute(
            """
            SELECT r.id,r.wire,r.signature,p.id,p.wire,p.signature
            FROM workflow_policy p JOIN workflow_review r ON r.policy=p.id
            WHERE r.request=? ORDER BY r.revision LIMIT 8193
        """,
            (subject.request.raw,),
        ).fetchall()
        require(
            len(rows) <= 8192, Code.RESOURCE_LIMIT, "workflow review decision budget"
        )
        return tuple(
            (identity, wire, signature, policy, rule, seal)
            for identity, wire, signature, policy, rule, seal in rows
        )

    @staticmethod
    def _assessment(
        accepted: VerifiedBasis,
        candidate: SignedCandidate,
        policy: RequiredReview,
        trust: _Trust,
        rows: tuple[tuple[bytes, bytes, bytes, bytes, bytes, bytes], ...],
        *,
        pending: ReviewDecision | None = None,
    ) -> bool:
        current = _subject(accepted, candidate, policy)
        histories = {policy.identity.raw: (policy, current)}
        known_epochs = {epoch.identity for epoch in trust.bundle.epochs}
        decisions = []
        for identity, raw, signature, policy_id, wire, seal in rows:
            found = histories.get(policy_id)
            if found is None:
                prior = RequiredReview.parse(wire)
                require(
                    prior.identity.raw == policy_id
                    and prior.roster.repository == accepted.repository
                    and prior.roster.epoch in known_epochs,
                    Code.INTEGRITY,
                    "historical review policy identity or epoch",
                )
                verify_ed25519(trust.bundle.trusted_root, wire, seal)
                found = histories[policy_id] = (
                    prior,
                    _subject(accepted, candidate, prior),
                )
            verified, subject = found
            fact = verify_review_statement(
                _statement(raw),
                signature,
                verified_roster=verified.roster,
                expected=subject,
            )
            require(
                fact.identity.raw == identity,
                Code.INTEGRITY,
                "stored review decision identity",
            )
            decisions.append(fact)
        if pending is not None:
            decisions.append(pending)
        return assess_reviews(
            current=current,
            required_counts=(policy.approvals,),
            members=frozenset(principal for _, principal in policy.roster.devices),
            decisions=tuple(decisions),
        ).eligible

    def _prepare_review(
        self, current: VerifiedBasis, candidate: SignedCandidate, trust: _Trust
    ) -> _ReviewGuard:
        with self._metadata._connection(read_only=False) as db:
            policy = self._policy(db, trust)
            subject = _subject(current, candidate, policy)
            rows = self._decisions(db, subject)
            guard = _ReviewGuard(policy.identity, _version(db))
        require(
            self._assessment(current, candidate, policy, trust, rows),
            Code.UNAVAILABLE,
            "required exact review is incomplete",
        )
        return guard

    def _check_review(self, db: sqlite3.Connection, guard: _ReviewGuard) -> None:
        row = _policy_row(db)
        if (
            guard.context is None
            or row is None
            or row[1] != guard.context.raw
            or _version(db) != guard.serial
        ):
            raise StoreError("Stale", "review policy or decisions changed")
