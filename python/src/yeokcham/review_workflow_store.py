"""Enforce current signed membership and review on reference acceptance."""

import hashlib
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self

from . import codec, content
from . import review_composed_schema as composed_schema
from . import review_workflow_schema as schema
from .archive_workflow_store import ArchiveWorkflowStore
from .archive_workflow_store import _Metadata as _ArchiveMetadata
from .authority_bundle import AuthorityBundle, EpochId
from .candidate_reference import SignedCandidate, VerifiedBasis
from .detached_store import UnknownProfile
from .errors import Code, ContentError, require
from .identities import RecordId, RepositoryId, SnapshotId
from .object_files import StoreError
from .reference_acceptance import ComposedIntent
from .reference_composition import SelectionPreview
from .reference_history_db import head_set
from .reference_reconcile import ReconcileIntent
from .reference_workflow_store import (
    ReferenceWorkflowReader,
    _accepted,
    _check_generation,
    _compose_exact,
    _read_candidate,
    _ReviewGuard,
    _selection,
    _selection_history,
    _Trust,
)
from .reference_workflow_store import (
    _ReaderMetadata as _ReferenceReaderMetadata,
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
from .signing_provider import ExternalEd25519Signer, verify_ed25519

_POLICY = b"yeokcham/reference/workflow-review/v2\0"
_REQUEST = b"yeokcham/reference/workflow-review-request/v2\0"
_COMPOSE_REQUEST = b"yeokcham/reference/workflow-composition-review/v2\0"
_COMPOSE_RESULT = b"yeokcham/reference/workflow-composition-review-result/v2\0"
_RESOLUTION_REQUEST = b"yeokcham/reference/workflow-proposal-resolution-review/v2\0"
DecisionRows = tuple[tuple[bytes, bytes, bytes, bytes, bytes, bytes], ...]


class _Metadata(_ArchiveMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)


class _ComposedMetadata(_Metadata):
    profile = composed_schema.PROFILE
    _marker_prefix = composed_schema.MARKER
    _expected_schema = staticmethod(composed_schema.expected_schema)
    _install_schema = staticmethod(composed_schema.install)


class _ReviewReaderMetadata(_ReferenceReaderMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)


class _ComposedReaderMetadata(_ReviewReaderMetadata):
    profile = composed_schema.PROFILE
    _marker_prefix = composed_schema.MARKER
    _expected_schema = staticmethod(composed_schema.expected_schema)


class ReviewWorkflowReader(ReferenceWorkflowReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        metadata: _ReviewReaderMetadata
        try:
            metadata = _ComposedReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        except UnknownProfile:
            metadata = _ReviewReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        return cls(metadata)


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


def _insert_policy(
    db: sqlite3.Connection, generation: int, policy: RequiredReview, signature: bytes
) -> None:
    db.execute(
        "INSERT INTO workflow_policy VALUES(?,?,?,?)",
        (generation, policy.identity.raw, policy.signing_bytes(), signature),
    )


def _policy_row(db: sqlite3.Connection) -> tuple[int, bytes, bytes, bytes] | None:
    row = db.execute("""
        SELECT generation,id,wire,signature FROM workflow_policy ORDER BY generation DESC LIMIT 1
    """).fetchone()
    if row is None:
        return None
    generation, identity, wire, signature = row
    return generation, identity, wire, signature


def _read_policy(db: sqlite3.Connection, trust: _Trust) -> RequiredReview:
    row = _policy_row(db)
    require(
        row is not None, Code.UNAVAILABLE, "repository needs a signed review policy"
    )
    assert row is not None
    policy = RequiredReview.parse(row[2])
    require(policy.identity.raw == row[1], Code.INTEGRITY, "review policy identity")
    _verify(policy, row[3], trust)
    return policy


def _version(db: sqlite3.Connection) -> int | None:
    value = db.execute("SELECT max(revision) FROM workflow_review").fetchone()[0]
    if value is not None and type(value) is not int:
        raise StoreError("InvalidStore", "review revision type")
    return value


def _policy_epoch(policy: RequiredReview, trust: _Trust) -> None:
    require(
        policy.roster.repository == trust.bundle.repository
        and trust.bundle.heads == (policy.roster.epoch,),
        Code.UNAVAILABLE,
        "review membership must be pinned to the current authority epoch",
    )


def _verify(policy: RequiredReview, signature: bytes, trust: _Trust) -> None:
    _policy_epoch(policy, trust)
    verify_ed25519(trust.bundle.trusted_root, policy.signing_bytes(), signature)


class InactiveReviewAuthor(ContentError):
    def __init__(self) -> None:
        super().__init__(
            Code.UNAVAILABLE, "candidate author has no current review principal"
        )


@dataclass(frozen=True)
class _ReviewTarget:
    repository: RepositoryId
    request: RecordId
    version: RecordId
    authors: tuple[bytes, ...]
    minimum_approvals: int = 0

    def subject(self, policy: RequiredReview) -> ReviewSubject:
        members = dict(policy.roster.devices)
        if (policy.approvals or self.minimum_approvals) and any(
            key not in members for key in self.authors
        ):
            raise InactiveReviewAuthor
        return ReviewSubject(
            self.request,
            self.version,
            policy.identity,
            frozenset(members[key] for key in self.authors if key in members),
        )


def _direct_target(current: VerifiedBasis, candidate: SignedCandidate) -> _ReviewTarget:
    require(
        candidate.intent.basis == current,
        Code.INTEGRITY,
        "Proposal base differs from current history. Run preview for next steps.",
    )
    return _ReviewTarget(
        current.repository,
        RecordId(
            hashlib.sha256(
                _REQUEST
                + current.repository.raw
                + current.record.raw
                + candidate.identity.raw
            ).digest()
        ),
        candidate.identity,
        (candidate.intent.author,),
    )


def _composed_target(
    preview: SelectionPreview, candidates: tuple[SignedCandidate, ...]
) -> _ReviewTarget:
    state = preview.state
    require(
        state is not None and len(preview.selected) >= 2,
        Code.UNAVAILABLE,
        "review requires an exact ready composition",
    )
    assert state is not None
    return _composed_review_target(preview.parent, preview.selected, state, candidates)


def _composed_review_target(
    current: VerifiedBasis,
    selected: tuple[RecordId, ...],
    state: SnapshotId,
    candidates: tuple[SignedCandidate, ...],
) -> _ReviewTarget:
    wire = codec.encode(
        [
            current.repository.raw,
            current.record.raw,
            current.state.raw,
            [item.raw for item in selected],
        ]
    )
    request = RecordId(hashlib.sha256(_COMPOSE_REQUEST + wire).digest())
    version = RecordId(
        hashlib.sha256(_COMPOSE_RESULT + request.raw + state.raw).digest()
    )
    return _ReviewTarget(
        current.repository,
        request,
        version,
        tuple(candidate.intent.author for candidate in candidates),
    )


def _accepted_composition_target(
    intent: ComposedIntent, candidates: tuple[SignedCandidate, ...]
) -> _ReviewTarget:
    if not intent.choices:
        return _composed_review_target(
            intent.parent, intent.selected, intent.result, candidates
        )
    wire = replace(intent, review_context=None).signing_bytes()
    request = RecordId(hashlib.sha256(_RESOLUTION_REQUEST + wire).digest())
    return _ReviewTarget(
        intent.parent.repository,
        request,
        RecordId(
            hashlib.sha256(_COMPOSE_RESULT + request.raw + intent.result.raw).digest()
        ),
        (intent.author, *(candidate.intent.author for candidate in candidates)),
        minimum_approvals=1,
    )


class ReviewWorkflowStore(ArchiveWorkflowStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_ComposedMetadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        metadata: _Metadata
        try:
            metadata = _ComposedMetadata.open(path, repository, timeout=timeout)
        except UnknownProfile:
            metadata = _Metadata.open(path, repository, timeout=timeout)
        return cls(metadata)

    def _supports_composition(self) -> bool:
        return self._metadata.profile == composed_schema.PROFILE

    def sign_review_policy(
        self, policy: RequiredReview, signer: ExternalEd25519Signer
    ) -> RecordId:
        store = self._metadata
        wire = policy.signing_bytes()
        with store._reader(), store._connection(read_only=False) as db:
            db.execute("BEGIN")
            trust = self._authority(db)
            require(trust is not None, Code.UNAVAILABLE, "missing pinned authority")
            assert trust is not None
            _policy_epoch(policy, trust)
            require(
                signer.public_key == trust.bundle.trusted_root,
                Code.INTEGRITY,
                "review policy signer differs from the pinned root",
            )
            row = _policy_row(db)
        if row is not None and row[1:3] == (policy.identity.raw, wire):
            return self.set_review_policy(policy, row[3])
        previous = None if row is None else RecordId(row[1])
        if previous != policy.parent:
            raise StoreError("Stale", "review policy parent changed")
        return self.set_review_policy(policy, signer.sign_exact(wire))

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
                _insert_policy(db, 0 if row is None else row[0] + 1, policy, signature)
            return policy.identity

    def _policy(self, db: sqlite3.Connection, trust: _Trust) -> RequiredReview:
        return _read_policy(db, trust)

    def review_subject(self, candidate: RecordId) -> ReviewSubject:
        store = self._metadata
        with store._reader():
            current, trust = self.accepted(), self._trust()
            with store._connection(read_only=False) as db:
                return _direct_target(current, _read_candidate(db, candidate)).subject(
                    self._policy(db, trust)
                )

    def _composition_target(
        self, selected: tuple[RecordId, ...]
    ) -> tuple[VerifiedBasis, _ReviewTarget, _Trust]:
        require(
            self._supports_composition(),
            Code.UNSUPPORTED,
            "composed review profile required",
        )
        store = self._metadata
        with store._connection(read_only=False) as db:
            db.execute("BEGIN")
            current, candidates, trust = _selection(db, store.repository, selected)
            history = _selection_history(db, store, current, candidates)
        preview, _ = _compose_exact(store, current, candidates, trust, history)
        return current, _composed_target(preview, candidates), trust

    def composition_review_subject(
        self, selected: tuple[RecordId, ...]
    ) -> ReviewSubject:
        return self.review_material(selected)[0]

    def review_material(
        self,
        selected: tuple[RecordId, ...],
        *,
        expected_parent: VerifiedBasis | None = None,
    ) -> tuple[ReviewSubject, ReviewRoster]:
        subject, policy, _ = self._review_material(
            selected, expected_parent=expected_parent
        )
        return subject, policy.roster

    def acceptance_review_context(
        self, selected: tuple[RecordId, ...], *, expected_parent: VerifiedBasis
    ) -> tuple[ReviewSubject, RecordId]:
        subject, _, context = self._review_material(
            selected, expected_parent=expected_parent, signing=True
        )
        assert context is not None
        return subject, context

    def eligible_review_context(
        self,
        selected: tuple[RecordId, ...],
        *,
        expected_parent: VerifiedBasis,
    ) -> tuple[ReviewSubject, RecordId | None]:
        """Return a signing context only when the current review cut permits acceptance."""
        subject, _, context = self._review_material(
            selected,
            expected_parent=expected_parent,
            signing=True,
            check_eligibility=True,
        )
        return subject, context

    def _review_material(
        self,
        selected: tuple[RecordId, ...],
        *,
        expected_parent: VerifiedBasis | None = None,
        signing: bool = False,
        check_eligibility: bool = False,
    ) -> tuple[ReviewSubject, RequiredReview, RecordId | None]:
        store = self._metadata
        with store._reader():
            if len(selected) == 1:
                current, trust = self.accepted(), self._trust()
                with store._connection(read_only=False) as db:
                    target = _direct_target(current, _read_candidate(db, selected[0]))
            else:
                current, target, trust = self._composition_target(selected)
            with store._connection(read_only=False) as db:
                db.execute("BEGIN")
                _check_generation(db, trust.generation)
                if (
                    expected_parent is not None and expected_parent != current
                ) or _accepted(db, store.repository) != current:
                    raise StoreError("Stale", "review parent advanced")
                policy = self._policy(db, trust)
                subject = target.subject(policy)
                if check_eligibility or (signing and store._governed_history):
                    rows = self._decisions(db, subject)
                    if check_eligibility and not self._assessment(
                        target, policy, trust.bundle, rows
                    ):
                        return subject, policy, None
                    return (
                        subject,
                        policy,
                        self._review_guard(policy, rows, _version(db)).context,
                    )
                return subject, policy, policy.identity

    def record_review(
        self,
        statement: ReviewStatement,
        signature: bytes,
        *,
        selected: tuple[RecordId, ...] | None = None,
        reconciliation: ReconcileIntent | None = None,
        resolution: ComposedIntent | None = None,
    ) -> RecordId:
        store = self._metadata
        with store._reader():
            if (
                sum(
                    target is not None
                    for target in (reconciliation, resolution, selected)
                )
                > 1
            ):
                raise ValueError("review requires one target")
            if resolution is not None:
                current, target, trust = self._resolution_review_inputs(resolution)
            elif reconciliation is not None:
                current, target, trust = self._reconciliation_review_inputs(
                    reconciliation
                )
            elif selected is None:
                current, trust = self.accepted(), self._trust()
                with store._connection(read_only=False) as db:
                    target = _direct_target(
                        current, _read_candidate(db, statement.subject.version)
                    )
            else:
                current, target, trust = self._composition_target(selected)
            with store._connection(read_only=False) as db:
                db.execute("BEGIN")
                policy = self._policy(db, trust)
                subject = target.subject(policy)
                rows = self._decisions(db, subject)
                guard = _ReviewGuard(policy.identity, _version(db))
            fact = verify_review_statement(
                statement, signature, verified_roster=policy.roster, expected=subject
            )
            if resolution is not None and fact.kind is DecisionKind.APPROVE:
                require(
                    fact.principal not in subject.authors,
                    Code.INVALID_CONTENT,
                    "resolution approval requires an independent reviewer",
                )
            if not any(previous[0] == fact.identity.raw for previous in rows):
                self._assessment(target, policy, trust.bundle, rows, pending=fact)
            with store._transaction("workflow-review") as db:
                _check_generation(db, trust.generation)
                self._check_review(db, guard)
                if db.execute("SELECT current FROM workflow_branch").fetchone() != (
                    current.record.raw,
                ):
                    raise StoreError("Stale", "review parent advanced")
                if (
                    reconciliation is not None
                    and head_set(db, current.record, peer=True) != reconciliation.heads
                ):
                    raise StoreError("Stale", "reviewed heads changed")
                if resolution is not None:
                    self._require_sole_head(db, current.record)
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

    def _resolution_review_inputs(
        self, intent: ComposedIntent
    ) -> tuple[VerifiedBasis, _ReviewTarget, _Trust]:
        require(
            bool(intent.choices) and intent.review_context is None,
            Code.INVALID_CONTENT,
            "review requires an unsigned proposal resolution",
        )
        candidates, trust, _ = self._qualify_composition(intent)
        return intent.parent, _accepted_composition_target(intent, candidates), trust

    def resolution_review(
        self, intent: ComposedIntent
    ) -> tuple[ReviewSubject, ReviewRoster, RecordId | None]:
        store = self._metadata
        with store._reader():
            current, target, trust = self._resolution_review_inputs(intent)
            with store._connection(read_only=False) as db:
                db.execute("BEGIN")
                _check_generation(db, trust.generation)
                if _accepted(db, store.repository) != current:
                    raise StoreError("Stale", "resolution parent advanced")
                self._require_sole_head(db, current.record)
                policy = self._policy(db, trust)
                subject = target.subject(policy)
                rows = self._decisions(db, subject)
                context = (
                    self._review_guard(policy, rows, _version(db)).context
                    if self._assessment(target, policy, trust.bundle, rows)
                    else None
                )
        return subject, policy.roster, context

    def _reconciliation_review_inputs(
        self, intent: ReconcileIntent
    ) -> tuple[VerifiedBasis, _ReviewTarget, _Trust]:
        raise ContentError(
            Code.UNSUPPORTED, "reconciliation review requires a governed store"
        )

    @staticmethod
    def _decisions(db: sqlite3.Connection, subject: ReviewSubject) -> DecisionRows:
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
        target: _ReviewTarget,
        policy: RequiredReview,
        trust: AuthorityBundle,
        rows: DecisionRows,
        *,
        pending: ReviewDecision | None = None,
    ) -> bool:
        current = target.subject(policy)
        histories = {policy.identity.raw: (policy, current)}
        known_epochs = {epoch.identity for epoch in trust.epochs}
        decisions = []
        for identity, raw, signature, policy_id, wire, seal in rows:
            found = histories.get(policy_id)
            if found is None:
                prior = RequiredReview.parse(wire)
                require(
                    prior.identity.raw == policy_id
                    and prior.roster.repository == target.repository
                    and prior.roster.epoch in known_epochs,
                    Code.INTEGRITY,
                    "historical review policy identity or epoch",
                )
                verify_ed25519(trust.trusted_root, wire, seal)
                found = histories[policy_id] = (
                    prior,
                    target.subject(prior),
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
            required_counts=(max(policy.approvals, target.minimum_approvals),),
            members=frozenset(principal for _, principal in policy.roster.devices),
            decisions=tuple(decisions),
        ).eligible

    def _prepare_review(
        self, current: VerifiedBasis, candidate: SignedCandidate, trust: _Trust
    ) -> _ReviewGuard:
        return self._required_review(_direct_target(current, candidate), trust)

    def _prepare_composition_review(
        self,
        intent: ComposedIntent,
        candidates: tuple[SignedCandidate, ...],
        trust: _Trust,
    ) -> _ReviewGuard:
        return self._required_review(
            _accepted_composition_target(intent, candidates), trust
        )

    def _required_review(self, target: _ReviewTarget, trust: _Trust) -> _ReviewGuard:
        with self._metadata._connection(read_only=False) as db:
            db.execute("BEGIN")
            policy = self._policy(db, trust)
            subject = target.subject(policy)
            rows = self._decisions(db, subject)
            guard = self._review_guard(policy, rows, _version(db))
        require(
            self._assessment(target, policy, trust.bundle, rows),
            Code.UNAVAILABLE,
            "required exact review is incomplete",
        )
        return guard

    def _review_guard(
        self, policy: RequiredReview, rows: DecisionRows, serial: int | None
    ) -> _ReviewGuard:
        return _ReviewGuard(policy.identity, serial)

    def _check_review(self, db: sqlite3.Connection, guard: _ReviewGuard) -> None:
        row = _policy_row(db)
        policy = guard.policy or guard.context
        if (
            policy is None
            or row is None
            or row[1] != policy.raw
            or _version(db) != guard.serial
        ):
            raise StoreError("Stale", "review policy or decisions changed")
