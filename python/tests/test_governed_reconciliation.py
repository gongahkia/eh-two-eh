"""Governed joins review a new exact result and retain the proof for peers."""

from dataclasses import replace

import pytest
from ed25519_fixture import authority_epoch, external_signer
from test_public_projection import state
from test_reference_workflow import cli
from test_restore_executor_qualification import REPO, SPACE, attached
from yeokcham import content
from yeokcham.acceptance_reference import AcceptanceIntent
from yeokcham.authority_bundle import verify_authority_bundle
from yeokcham.candidate_reference import BasisKind, TopicId, VerifiedBasis
from yeokcham.errors import ContentError
from yeokcham.governed_workflow_store import GovernedWorkflowStore
from yeokcham.identities import RecordId
from yeokcham.object_files import StoreError
from yeokcham.public_projection import Selection
from yeokcham.reference_reconcile import ReconcileIntent, SignedReconciliation
from yeokcham.review_policy import DecisionKind, PrincipalId
from yeokcham.review_reference import ReviewRoster, ReviewStatement
from yeokcham.review_workflow_store import RequiredReview
from yeokcham.snapshot_packet import freeze_snapshot


def test_governed_join_carries_exact_review_and_rolls_back_before_commit(tmp_path):
    root, proposer, reviewer = [
        external_signer(tmp_path / name) for name in ("root", "proposer", "reviewer")
    ]
    wire = authority_epoch(root, REPO, 0, None, [[proposer.public_key, 7]])
    epoch = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(wire,)
    ).heads[0]
    roster = ReviewRoster(
        REPO,
        epoch,
        tuple(
            sorted(
                [
                    (proposer.public_key, PrincipalId(b"p" * 32)),
                    (reviewer.public_key, PrincipalId(b"r" * 32)),
                ]
            )
        ),
    )
    policy = RequiredReview(None, roster, 1)
    policy_signature = root.sign_exact(policy.signing_bytes())
    base, objects = state({b"choice": (content.Mode.REGULAR, b"baseline")})
    genesis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"g" * 32), base)
    profile = "governed-workflow"

    def decision(subject, kind, serial, parents=(), signer=reviewer):
        result = ReviewStatement(
            roster.identity, signer.public_key, subject, kind, serial, parents
        )
        return result, signer.sign_exact(result.signing_bytes())

    def branch(store, work, value):
        store.set_authority(root.public_key, (wire,))
        store.set_review_policy(policy, policy_signature)
        store.seed(genesis, freeze_snapshot(base, objects.get))
        (work / "choice").write_bytes(value)
        saved = store.save_attached(SPACE, b"edit")
        store.reserve(
            saved.capture,
            b"pub",
            topic=TopicId(value * 16),
            previous=None,
            basis=genesis,
            selections=(Selection((b"choice",)),),
            epoch=epoch,
            author=proposer.public_key,
        )
        candidate = store.publish(SPACE, b"pub", proposer)
        subject = store.review_subject(candidate.identity)
        store.record_review(*decision(subject, DecisionKind.APPROVE, 0))
        _, context = store.acceptance_review_context(
            (candidate.identity,), expected_parent=genesis
        )
        intent = AcceptanceIntent(
            genesis,
            candidate.identity,
            candidate.intent.state,
            epoch,
            proposer.public_key,
            context,
        )
        return store.accept_intent(b"accept", intent, proposer)

    bodies = {}
    with attached(tmp_path / "right", store_type=GovernedWorkflowStore) as (
        right,
        _,
        work,
        _,
    ):
        other = branch(right, work, b"r")
        incoming = right.offer_incremental(other.record, proposer, bodies.__setitem__)
    with attached(tmp_path / "left", store_type=GovernedWorkflowStore) as (
        left,
        path,
        work,
        _,
    ):
        own = branch(left, work, b"l")
        pins = {"root": root.public_key, "epoch": epoch, "policy": policy.identity}
        left.receive_incremental(incoming, bodies.get, record=other.record, **pins)
        (work / "private").write_bytes(b"keep private")
        with pytest.raises(ContentError, match="competing accepted heads"):
            left.catch_up(other.record, proposer)
        assert left.accepted() == own
        args = (
            "workflow-status",
            "--reconcile",
            "--epoch",
            epoch.hex(),
            "--author",
            proposer.public_key.hex(),
        )
        assert cli(path, *args, profile=profile)["status"] == "Conflicted"
        choice = ("--choose", f"choice={other.record.hex()}")
        preview = cli(path, *args, *choice, profile=profile)
        assert (
            preview["status"] == "ReviewRequired" and "signing_bytes_hex" not in preview
        )
        proposal = tmp_path / "proposal"
        proposal.write_bytes(bytes.fromhex(preview["review_intent_hex"]))
        intent = ReconcileIntent.decode_if_reconcile(proposal.read_bytes())
        assert intent is not None and intent.result == other.state
        subject, _, _ = left.reconciliation_review(intent)
        left.record_review(
            *decision(subject, DecisionKind.APPROVE, 0, signer=proposer),
            reconciliation=intent,
        )
        assert cli(path, *args, *choice, profile=profile)["status"] == "ReviewRequired"
        with pytest.raises(ContentError, match="required exact review"):
            left.accept_intent(b"join", intent, proposer)
        review_args = (
            "workflow-review",
            "approve",
            "--reconcile",
            proposal,
            "--author",
            reviewer.public_key.hex(),
        )
        review = cli(path, *review_args, profile=profile)
        message = bytes.fromhex(review["signing_bytes_hex"])
        signature = tmp_path / "review.sig"
        signature.write_bytes(reviewer.sign_exact(message))
        approval = cli(path, *review_args, "--signature", signature, profile=profile)
        changed = ("--choose", f"choice={own.record.hex()}")
        assert cli(path, *args, *changed, profile=profile)["status"] == "ReviewRequired"
        ready = cli(path, *args, *choice, profile=profile)
        reviewed = ReconcileIntent.decode_if_reconcile(
            bytes.fromhex(ready["signing_bytes_hex"])
        )
        assert reviewed is not None and reviewed.review_context is not None
        assert replace(reviewed, review_context=None) == intent
        left.record_review(
            *decision(
                subject,
                DecisionKind.WITHDRAW,
                1,
                (RecordId.from_hex(approval["record"]),),
            ),
            reconciliation=intent,
        )
        with pytest.raises(ContentError, match="required exact review"):
            left.accept_intent(b"join", reviewed, proposer)
        # Replay the latest reviewer lineage through a fresh, exact approval.
        withdrawn = decision(
            subject, DecisionKind.WITHDRAW, 1, (RecordId.from_hex(approval["record"]),)
        )
        withdrawal = left.record_review(*withdrawn, reconciliation=intent)
        renewed = left.record_review(
            *decision(subject, DecisionKind.APPROVE, 2, (withdrawal,)),
            reconciliation=intent,
        )
        ready = cli(path, *args, *choice, profile=profile)
        exact = ReconcileIntent.decode_if_reconcile(
            bytes.fromhex(ready["signing_bytes_hex"])
        )
        assert (
            exact is not None and exact.review_context is not None and exact != reviewed
        )
        sealed = SignedReconciliation(exact, proposer.sign_exact(exact.signing_bytes()))

        later = []

        def supersede(event):
            if event == "workflow-reconcile-before-requalify":
                later.append(
                    left.record_review(
                        *decision(subject, DecisionKind.WITHDRAW, 3, (renewed,)),
                        reconciliation=intent,
                    )
                )

        left._metadata.fault = supersede
        with pytest.raises(StoreError, match="review policy or decisions changed"):
            left.accept(b"join", sealed)
        left._metadata.fault = None
        left.record_review(
            *decision(subject, DecisionKind.APPROVE, 4, tuple(later)),
            reconciliation=intent,
        )
        ready = cli(path, *args, *choice, profile=profile)
        exact = ReconcileIntent.decode_if_reconcile(
            bytes.fromhex(ready["signing_bytes_hex"])
        )
        assert exact is not None
        sealed = SignedReconciliation(exact, proposer.sign_exact(exact.signing_bytes()))

        def cut(event):
            if event == "workflow-reconcile-before-commit":
                raise RuntimeError("interrupted governed join")

        left._metadata.fault = cut
        with pytest.raises(RuntimeError, match="interrupted governed join"):
            left.accept(b"join", sealed)
        with left._metadata._connection() as db:
            assert db.execute(
                "SELECT count(*) FROM workflow_review_receipt"
            ).fetchone() == (2,)
            assert db.execute(
                "SELECT count(*) FROM workflow_reconciled"
            ).fetchone() == (0,)
        left._metadata.fault = None
        accepted = left.accept(b"join", sealed)
        assert left.accept(b"join", sealed) == accepted
        assert (work / "private").read_bytes() == b"keep private"
        history = left.offer_incremental(accepted.record, proposer, bodies.__setitem__)
        assert history.governance is not None
        with GovernedWorkflowStore.initialize(tmp_path / "clone", REPO) as clone:
            incomplete = replace(
                history.governance,
                receipts=tuple(
                    item
                    for item in history.governance.receipts
                    if item[0] != accepted.record
                ),
            )
            with pytest.raises(ContentError, match="review cuts must cover"):
                clone.receive_incremental(
                    replace(history, governance=incomplete),
                    bodies.get,
                    record=accepted.record,
                    **pins,
                )
            copied = clone.receive_incremental(
                history, bodies.get, record=accepted.record, **pins
            )
            assert copied.current == accepted and copied.heads == (accepted.record,)
