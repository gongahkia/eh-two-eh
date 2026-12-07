"""Exchange accepted history with exact required-review evidence."""

import hashlib
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Self

from . import archive_workflow_schema, codec, content, membership_receipt_schema
from . import governed_workflow_schema as schema
from .authority_bundle import (
    AuthorityBundle,
    AuthorityEpoch,
    Grant,
    Permission,
    sign_initial_epoch,
    sign_successor_epoch,
    verify_authority_bundle,
    verify_authority_extension,
)
from .candidate_reference import BasisKind, SignedCandidate, VerifiedBasis
from .errors import Code, ContentError, require
from .identities import RecordId, RepositoryId, SnapshotId, TreeId
from .object_files import StoreError
from .reference_acceptance import ComposedIntent
from .reference_history import (
    MAX_INCREMENTAL_METADATA,
    AcceptedRecord,
    GovernanceEvidence,
    HistoryCheckpoint,
    HistoryGraph,
)
from .reference_history_db import genesis, head_set
from .reference_reconcile import ReconcileIntent
from .reference_workflow_store import (
    _accepted,
    _check_generation,
    _insert_authority,
    _install_basis,
    _ReviewGuard,
    _Trust,
)
from .review_policy import PrincipalId, ReviewSubject
from .review_proof import ReviewProof, review_context
from .review_reference import ReviewRoster
from .review_workflow_store import (
    DecisionRows,
    RequiredReview,
    ReviewWorkflowReader,
    ReviewWorkflowStore,
    _accepted_composition_target,
    _direct_target,
    _insert_policy,
    _policy_row,
    _ReviewTarget,
    _version,
)
from .review_workflow_store import (
    _ComposedMetadata as _ReviewMetadata,
)
from .review_workflow_store import (
    _ComposedReaderMetadata as _ReviewReaderMetadata,
)
from .signing_provider import ExternalEd25519Signer, verify_ed25519

MAX_POLICIES = 128


def _reconciliation_target(intent: ReconcileIntent) -> _ReviewTarget:
    # The proposed join stays the same when roster authority is renewed.
    choices: list[codec.Value] = [
        [list(item.path), item.head.raw, item.context.raw] for item in intent.choices
    ]
    scope = codec.encode(
        [
            intent.repository.raw,
            [head.raw for head in intent.heads],
            intent.result.raw,
            choices,
            intent.author,
        ]
    )
    request = RecordId(
        hashlib.sha256(
            b"yeokcham/reference/reconciliation-review/v2\0" + scope
        ).digest()
    )
    return _ReviewTarget(
        intent.repository, request, RecordId(intent.result.raw), (intent.author,)
    )


class _Metadata(_ReviewMetadata):
    _seeded_attachment = True
    _peer_history = True
    _governed_history = True
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)

    def _known_schema(self, rows: tuple[tuple[str, str, str, str], ...]) -> bool:
        rows = membership_receipt_schema.base_schema(
            archive_workflow_schema.base_schema(rows)
        )
        return rows == schema.expected_schema() or rows == schema.portable_schema()


class _ArchiveInstallMetadata(_Metadata):
    @staticmethod
    def _install_schema(
        connection: sqlite3.Connection, *, ddl: str = schema.PORTABLE_DDL
    ) -> None:
        schema.install(connection, ddl=ddl)


class _ReaderMetadata(_ReviewReaderMetadata):
    _seeded_attachment = True
    _peer_history = True
    _governed_history = True
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)

    def _known_schema(self, rows: tuple[tuple[str, str, str, str], ...]) -> bool:
        rows = membership_receipt_schema.base_schema(
            archive_workflow_schema.base_schema(rows)
        )
        return rows == schema.expected_schema() or rows == schema.portable_schema()


def _policies(db: sqlite3.Connection) -> tuple[tuple[bytes, bytes], ...]:
    rows = db.execute(
        "SELECT wire,signature FROM workflow_policy ORDER BY generation LIMIT ?",
        (MAX_POLICIES + 1,),
    ).fetchall()
    require(
        len(rows) <= MAX_POLICIES, Code.RESOURCE_LIMIT, "portable policy history bound"
    )
    return tuple((wire, sig) for wire, sig in rows)


def _retain_receipt(db: sqlite3.Connection, record: RecordId, proof: bytes) -> None:
    row = db.execute(
        "SELECT proof FROM workflow_review_receipt WHERE record=?", (record.raw,)
    ).fetchone()
    if row is None:
        db.execute(
            "INSERT INTO workflow_review_receipt VALUES(?,?)", (record.raw, proof)
        )
    elif row != (proof,):
        raise StoreError("InvalidStore", "original review proof differs")


class GovernedWorkflowReader(ReviewWorkflowReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _ReaderMetadata.open(path, repository, timeout=timeout, read_only=True)
        )


class GovernedWorkflowStore(ReviewWorkflowStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_Metadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def initialize_archive_stage(cls, path: Path, repository: RepositoryId) -> Self:
        return cls(_ArchiveInstallMetadata.initialize(path, repository))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_Metadata.open(path, repository, timeout=timeout))

    def initialize_team(
        self,
        publisher: bytes | tuple[bytes, ...],
        reviewer: bytes | tuple[bytes, ...],
        signer: ExternalEd25519Signer,
    ) -> tuple[VerifiedBasis, RequiredReview]:
        publishers = (publisher,) if isinstance(publisher, bytes) else publisher
        reviewers = (reviewer,) if isinstance(reviewer, bytes) else reviewer
        require(
            bool(publishers and reviewers),
            Code.INVALID_CONTENT,
            "team needs a publisher and a reviewer",
        )
        keys = (*publishers, *reviewers)
        require(2 <= len(keys) <= 256, Code.RESOURCE_LIMIT, "team key count")
        require(
            all(type(key) is bytes and len(key) == 32 for key in keys)
            and len(set(keys)) == len(keys),
            Code.INVALID_CONTENT,
            "team init requires distinct Ed25519 keys for publishers and reviewers",
        )
        store = self._metadata
        repository, root = store.repository, signer.public_key
        epoch = sign_initial_epoch(
            repository,
            (
                *(Grant(key, Permission.PUBLISH) for key in publishers),
                *(
                    Grant(key, Permission.ACCEPT | Permission.BRANCH)
                    for key in reviewers
                ),
            ),
            signer,
        )
        bundle = verify_authority_bundle(
            repository=repository, trusted_root=root, records=(epoch,)
        )
        devices = tuple((key, PrincipalId(key)) for key in sorted(keys))
        policy = RequiredReview(
            None, ReviewRoster(repository, bundle.heads[0], devices), 1
        )
        signature = signer.sign_exact(policy.signing_bytes())

        tree = content.encode_tree(())
        tree_id = codec.object_id(tree)
        snapshot = content.encode_snapshot(TreeId(tree_id.raw))
        state_id = codec.object_id(snapshot)
        state = SnapshotId(state_id.raw)
        record = RecordId(
            hashlib.sha256(
                b"yeokcham/reference/team-genesis/v2\0"
                + policy.identity.raw
                + state.raw
            ).digest()
        )
        basis = VerifiedBasis(repository, BasisKind.ACCEPTED, record, state)
        with store._reader():
            store._publish(
                state, {tree_id: tree, state_id: snapshot}.get, reuse_existing=True
            )
            with store._transaction("team-init") as db:
                # Compare the original pins even when acceptance or governance has advanced.
                authority = db.execute(
                    "SELECT generation,root,proof FROM workflow_authority ORDER BY generation LIMIT 1"
                ).fetchone()
                first_policy = db.execute(
                    "SELECT generation,id,wire,signature FROM workflow_policy ORDER BY generation LIMIT 1"
                ).fetchone()
                original = genesis(db, repository)
                if authority is None and original is None and first_policy is None:
                    _insert_authority(db, 0, root, (epoch,))
                    _install_basis(db, basis)
                    _insert_policy(db, 0, policy, signature)
                elif (
                    original != basis
                    or authority != (0, root, codec.encode([epoch]))
                    or first_policy
                    != (0, policy.identity.raw, policy.signing_bytes(), signature)
                ):
                    raise StoreError(
                        "RequestMismatch",
                        "existing team setup differs; inspect the pinned authority, branch and review policy",
                    )
                else:
                    store._seal()
        return basis, policy

    def change_publisher(
        self, key: bytes, signer: ExternalEd25519Signer, *, add: bool
    ) -> tuple[RequiredReview, bool]:
        """Advance authority and review membership in the same transaction."""
        require(
            type(key) is bytes and len(key) == 32, Code.INVALID_CONTENT, "publisher key"
        )

        def change(
            grants: dict[bytes, int],
            devices: dict[bytes, PrincipalId],
            _: AuthorityEpoch | None,
        ) -> bool:
            current = grants.get(key)
            require(
                (current is None and key not in devices)
                or (current == Permission.PUBLISH and key in devices),
                Code.INVALID_CONTENT,
                "team membership commands only change publisher-only keys",
            )
            if add == (current is not None):
                return False
            if add:
                require(
                    PrincipalId(key) not in devices.values(),
                    Code.INVALID_CONTENT,
                    "publisher key overlaps an existing review principal",
                )
                grants[key] = Permission.PUBLISH
                devices[key] = PrincipalId(key)
            else:
                del grants[key]
                del devices[key]
            return True

        return self._change_team(signer, change)

    def replace_reviewer(
        self, old: bytes, new: bytes, signer: ExternalEd25519Signer
    ) -> tuple[RequiredReview, bool]:
        """Replace an accepting key while retaining historical authority and approvals."""
        require(
            all(type(key) is bytes and len(key) == 32 for key in (old, new))
            and old != new,
            Code.INVALID_CONTENT,
            "replacement needs two distinct reviewer keys",
        )
        permissions = Permission.ACCEPT | Permission.BRANCH

        def change(
            grants: dict[bytes, int],
            devices: dict[bytes, PrincipalId],
            parent: AuthorityEpoch | None,
        ) -> bool:
            previous = (
                {}
                if parent is None
                else {grant.public_key: grant.permissions for grant in parent.grants}
            )
            if (
                old not in grants
                and previous.pop(old, None) == permissions
                and new not in previous
                and {**previous, new: permissions} == grants
                and devices.get(new) == PrincipalId(new)
            ):
                return False
            require(
                grants.get(old) == permissions and old in devices,
                Code.INVALID_CONTENT,
                "old key is not a current accepting reviewer",
            )
            require(
                new not in grants
                and new not in devices
                and PrincipalId(new) not in devices.values(),
                Code.INVALID_CONTENT,
                "use a new reviewer key outside the current team roster",
            )
            del grants[old]
            del devices[old]
            grants[new] = permissions
            devices[new] = PrincipalId(new)
            return True

        return self._change_team(signer, change)

    def _change_team(
        self,
        signer: ExternalEd25519Signer,
        change: Callable[
            [dict[bytes, int], dict[bytes, PrincipalId], AuthorityEpoch | None], bool
        ],
    ) -> tuple[RequiredReview, bool]:
        store = self._metadata
        with store._reader():
            with store._connection(read_only=False) as db:
                db.execute("BEGIN")
                trust = self._authority(db)
                require(
                    trust is not None, Code.UNAVAILABLE, "initialize the team first"
                )
                assert trust is not None
                policy = self._policy(db, trust)
                row = _policy_row(db)
                assert row is not None
            root = trust.bundle.trusted_root
            require(
                signer.public_key == root,
                Code.INTEGRITY,
                "expected the pinned authority signer",
            )
            previous = next(
                epoch
                for epoch in trust.bundle.epochs
                if epoch.identity == policy.roster.epoch
            )
            grants = {grant.public_key: grant.permissions for grant in previous.grants}
            devices = dict(policy.roster.devices)
            parent = next(
                (
                    epoch
                    for epoch in trust.bundle.epochs
                    if epoch.identity == previous.parent
                ),
                None,
            )
            if not change(grants, devices, parent):
                store._seal()
                return policy, False

            require(
                row[0] + 1 < MAX_POLICIES,
                Code.RESOURCE_LIMIT,
                "portable policy history bound",
            )
            require(
                len(set(devices.values())) >= policy.approvals,
                Code.INVALID_CONTENT,
                "membership change leaves too few review principals",
            )
            wire = sign_successor_epoch(
                store.repository,
                previous,
                tuple(Grant(device, flags) for device, flags in grants.items()),
                signer,
            )
            records = tuple(sorted((*trust.records, wire)))
            bundle = verify_authority_extension(trust.bundle.checkpoint, records)
            successor = RequiredReview(
                policy.identity,
                ReviewRoster(
                    store.repository, bundle.heads[0], tuple(sorted(devices.items()))
                ),
                policy.approvals,
            )
            signature = signer.sign_exact(successor.signing_bytes())
            with store._transaction("team-membership") as db:
                _check_generation(db, trust.generation)
                if _policy_row(db) != row:
                    raise StoreError("Stale", "review policy advanced")
                _insert_authority(db, trust.generation + 1, root, records)
                _insert_policy(db, row[0] + 1, successor, signature)
            return successor, True

    def _supports_composition(self) -> bool:
        return True

    def _reconciliation_review_inputs(
        self, intent: ReconcileIntent
    ) -> tuple[VerifiedBasis, _ReviewTarget, _Trust]:
        require(
            len(intent.heads) > 1 and intent.review_context is None,
            Code.INVALID_CONTENT,
            "review requires an unsigned reconciliation proposal",
        )
        status, trust, _ = self._qualify_reconciliation(intent)
        return status.current, _reconciliation_target(intent), trust

    def reconciliation_review(
        self, intent: ReconcileIntent
    ) -> tuple[ReviewSubject, ReviewRoster, RecordId | None]:
        store = self._metadata
        with store._reader():
            current, target, trust = self._reconciliation_review_inputs(intent)
            with store._connection(read_only=False) as db:
                db.execute("BEGIN")
                _check_generation(db, trust.generation)
                if (
                    _accepted(db, store.repository) != current
                    or head_set(db, current.record, peer=True) != intent.heads
                ):
                    raise StoreError("Stale", "reviewed heads changed")
                policy = self._policy(db, trust)
                subject = target.subject(policy)
                rows = self._decisions(db, subject)
                context = (
                    self._review_guard(policy, rows, _version(db)).context
                    if self._assessment(target, policy, trust.bundle, rows)
                    else None
                )
        return subject, policy.roster, context

    def _require_reconciliation_review(
        self, intent: ReconcileIntent, trust: _Trust
    ) -> _ReviewGuard:
        if len(intent.heads) == 1:
            return super()._require_reconciliation_review(intent, trust)
        guard = self._required_review(_reconciliation_target(intent), trust)
        require(
            intent.review_context == guard.context,
            Code.INTEGRITY,
            "reconciliation review cut changed",
        )
        return guard

    def _review_guard(
        self, policy: RequiredReview, rows: DecisionRows, serial: int | None
    ) -> _ReviewGuard:
        proof = ReviewProof(
            policy.identity,
            tuple(
                (RecordId(identity), RecordId(rule), wire, sig)
                for identity, wire, sig, rule, _, _ in sorted(rows)
            ),
        ).encode()
        return _ReviewGuard(review_context(proof), serial, policy.identity, proof)

    def _seal_review(
        self, db: sqlite3.Connection, record: RecordId, guard: _ReviewGuard
    ) -> None:
        if guard.proof is None or guard.context is None:
            raise StoreError(
                "InvalidStore", "governed acceptance lacks a frozen review cut"
            )
        _retain_receipt(db, record, guard.proof)

    def _governance_head(self, db: sqlite3.Connection) -> RecordId | None:
        row = _policy_row(db)
        return None if row is None else RecordId(row[1])

    def _export_governance(
        self, db: sqlite3.Connection, graph: HistoryGraph
    ) -> tuple[RecordId | None, GovernanceEvidence | None]:
        head = self._governance_head(db)
        require(head is not None, Code.UNAVAILABLE, "missing governed policy chain")
        policies = _policies(db)
        size = sum(len(wire) + len(signature) for wire, signature in policies)
        receipts = []
        for identity in sorted(
            graph.accepted.keys() - {graph.genesis.record}, key=lambda item: item.raw
        ):
            row = db.execute(
                "SELECT length(proof) FROM workflow_review_receipt WHERE record=?",
                (identity.raw,),
            ).fetchone()
            if row is None:
                raise ContentError(
                    Code.UNAVAILABLE, "accepted record lacks its original review cut"
                )
            size += row[0] + 40
            require(
                size <= MAX_INCREMENTAL_METADATA,
                Code.RESOURCE_LIMIT,
                "portable review evidence budget",
            )
            proof = db.execute(
                "SELECT proof FROM workflow_review_receipt WHERE record=?",
                (identity.raw,),
            ).fetchone()
            assert proof is not None
            receipts.append((identity, proof[0]))
        return head, GovernanceEvidence(policies, tuple(receipts))

    def _verify_governance(
        self,
        graph: HistoryGraph,
        checkpoint: HistoryCheckpoint,
        evidence: GovernanceEvidence | None,
        trust: AuthorityBundle,
    ) -> None:
        require(
            evidence is not None, Code.UNAVAILABLE, "missing portable review evidence"
        )
        assert evidence is not None
        require(
            1 <= len(evidence.policies) <= MAX_POLICIES,
            Code.RESOURCE_LIMIT,
            "portable policy history bound",
        )
        epoch_order = {value.identity: value.serial for value in trust.epochs}
        policies: dict[RecordId, tuple[int, RequiredReview, bytes, bytes]] = {}
        parent = None
        epoch_serial = -1
        for number, (wire, sig) in enumerate(evidence.policies):
            policy = RequiredReview.parse(wire)
            serial = epoch_order.get(policy.roster.epoch, -1)
            require(
                policy.roster.repository == trust.repository
                and policy.parent == parent
                and serial >= 0
                and serial >= epoch_serial,
                Code.INTEGRITY,
                "review policy chain or authority rollback",
            )
            verify_ed25519(trust.trusted_root, wire, sig)
            parent, epoch_serial = policy.identity, serial
            policies[parent] = (number, policy, wire, sig)
        require(
            parent == checkpoint.policy and policy.roster.epoch == checkpoint.epoch,
            Code.INTEGRITY,
            "checkpoint review policy or epoch differs",
        )

        receipts = dict(evidence.receipts)
        exact_records = graph.accepted.keys() - {graph.genesis.record}
        require(
            tuple(identity for identity, _ in evidence.receipts)
            == tuple(sorted(exact_records, key=lambda identity: identity.raw)),
            Code.INTEGRITY,
            "review cuts must cover exactly the accepted records",
        )
        candidates: dict[RecordId, SignedCandidate] = {}
        accepted_policy = {graph.genesis.record: -1}
        for row, item in graph.records:
            if not isinstance(item, AcceptedRecord):
                candidates[row.identity] = item
                continue
            intent = item.signed.intent
            raw = receipts[row.identity]
            require(
                review_context(raw) == intent.review_context,
                Code.INTEGRITY,
                "review cut differs from signed acceptance",
            )
            proof = ReviewProof.decode(raw)
            admitted = policies.get(proof.policy)
            require(
                admitted is not None, Code.UNAVAILABLE, "review receipt policy missing"
            )
            assert admitted is not None
            generation, policy, _, _ = admitted
            require(
                all(generation >= accepted_policy[parent] for parent in item.parents)
                and intent.epoch == policy.roster.epoch,
                Code.INTEGRITY,
                "acceptance review policy regresses or differs from signed epoch",
            )
            if isinstance(intent, ReconcileIntent):
                target = _reconciliation_target(intent)
            elif isinstance(intent, ComposedIntent):
                target = _accepted_composition_target(
                    intent,
                    tuple(candidates[identity] for identity in item.selected),
                )
            else:
                target = _direct_target(intent.parent, candidates[intent.selected])
            rows = []
            for decision, authorizing, wire, sig in proof.decisions:
                authorized = policies.get(authorizing)
                require(
                    authorized is not None and authorized[0] <= generation,
                    Code.INTEGRITY,
                    "review decision uses an unavailable or future policy",
                )
                assert authorized is not None
                rows.append(
                    (
                        decision.raw,
                        wire,
                        sig,
                        authorizing.raw,
                        authorized[2],
                        authorized[3],
                    )
                )
            require(
                self._assessment(target, policy, trust, tuple(rows)),
                Code.UNAVAILABLE,
                "portable required review is incomplete",
            )
            accepted_policy[row.identity] = generation

    def _install_governance(
        self, db: sqlite3.Connection, evidence: GovernanceEvidence | None
    ) -> None:
        assert evidence is not None
        have = _policies(db)
        if have != evidence.policies[: len(have)]:
            raise StoreError(
                "Stale",
                "remote policy chain omits or conflicts with locally pinned policy",
            )
        for generation, (wire, sig) in enumerate(
            evidence.policies[len(have) :], start=len(have)
        ):
            policy = RequiredReview.parse(wire)
            db.execute(
                "INSERT INTO workflow_policy VALUES(?,?,?,?)",
                (generation, policy.identity.raw, wire, sig),
            )
        for record, proof in evidence.receipts:
            _retain_receipt(db, record, proof)
