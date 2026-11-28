"""Qualify atomic current-review enforcement in a durable reference repository."""

import pytest
from ed25519_fixture import authority_epoch, external_signer
from test_public_projection import state
from test_restore_executor_qualification import REPO, SPACE, attached
from yeokcham import content
from yeokcham.acceptance_reference import sign_acceptance
from yeokcham.authority_bundle import verify_authority_bundle
from yeokcham.candidate_reference import (
    BasisKind,
    TopicId,
    VerifiedBasis,
    VerifiedCandidate,
)
from yeokcham.errors import ContentError
from yeokcham.identities import RecordId
from yeokcham.object_files import StoreError
from yeokcham.public_projection import Selection
from yeokcham.review_policy import DecisionKind, PrincipalId
from yeokcham.review_reference import ReviewRoster, ReviewStatement
from yeokcham.review_workflow_store import RequiredReview, ReviewWorkflowStore
from yeokcham.snapshot_packet import freeze_snapshot


def test_acceptance_rechecks_durable_membership_and_withdrawal(tmp_path):
    root = external_signer(tmp_path / "root.pem")
    author = external_signer(tmp_path / "author.pem")
    reviewer = external_signer(tmp_path / "reviewer.pem")
    replacement = external_signer(tmp_path / "replacement.pem")
    genesis = authority_epoch(
        root, REPO, 0, None, sorted([[author.public_key, 1], [reviewer.public_key, 6]])
    )
    authority = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(genesis,)
    )
    epoch = authority.heads[0]
    author_member = PrincipalId(b"a" * 32)
    reviewer_member = PrincipalId(b"r" * 32)
    devices = tuple(
        sorted(
            (
                (author.public_key, author_member),
                (reviewer.public_key, reviewer_member),
            )
        )
    )
    roster = ReviewRoster(REPO, epoch, devices)
    policy = RequiredReview(None, roster, 1)
    snap, objects = state({b"base": (content.Mode.REGULAR, b"base")})
    basis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"g" * 32), snap)
    with attached(tmp_path / "repo", store_type=ReviewWorkflowStore) as (
        store,
        path,
        work,
        _,
    ):
        store.set_authority(root.public_key, (genesis,))
        store.seed(basis, freeze_snapshot(snap, objects.get))
        (work / "change").write_bytes(b"exact reviewed bytes")
        saved = store.save_attached(SPACE, b"save")
        store.reserve(
            saved.capture,
            b"pub",
            topic=TopicId(b"t" * 16),
            previous=None,
            basis=basis,
            selections=(Selection((b"change",)),),
            epoch=epoch,
            author=author.public_key,
        )
        published = store.publish(SPACE, b"pub", author)
        offer = store.offer(published.identity)
        selected = VerifiedCandidate(published.identity, published.intent, offer.packet)
        signed = sign_acceptance(
            current=basis,
            selected=selected,
            authority=authority,
            expected_epoch=epoch,
            signer=reviewer,
            review_context=policy.identity,
        )
        with pytest.raises(ContentError, match="signed review policy"):
            store.accept(b"accept", signed)
        with pytest.raises(ContentError, match="signature did not verify"):
            store.set_review_policy(policy, author.sign_exact(policy.signing_bytes()))
        store.set_review_policy(policy, root.sign_exact(policy.signing_bytes()))
        subject = store.review_subject(published.identity)

        def record(writer, signer, kind, serial=0, parents=(), clears=None):
            statement = ReviewStatement(
                roster.identity,
                signer.public_key,
                subject,
                kind,
                serial,
                parents,
                clears,
            )
            return writer.record_review(
                statement, signer.sign_exact(statement.signing_bytes())
            )

        record(store, author, DecisionKind.APPROVE)
        with pytest.raises(ContentError, match="required exact review is incomplete"):
            store.accept(b"accept", signed)
        approval = record(store, reviewer, DecisionKind.APPROVE)

        def withdraw(event):
            if event == "workflow-accept-before-requalify":
                with ReviewWorkflowStore.open(path, REPO) as other:
                    record(other, reviewer, DecisionKind.WITHDRAW, 1, (approval,))

        store._metadata._event = withdraw
        with pytest.raises(StoreError, match="review policy or decisions changed"):
            store.accept(b"accept", signed)
        assert store.accepted() == basis

    with ReviewWorkflowStore.open(path, REPO) as store:
        with pytest.raises(ContentError, match="required exact review is incomplete"):
            store.accept(b"accept", signed)
        withdrawal = record(store, reviewer, DecisionKind.WITHDRAW, 1, (approval,))
        blocker = record(store, reviewer, DecisionKind.BLOCK, 2, (withdrawal,))
        successor = RequiredReview(policy.identity, roster, 1)
        store.set_review_policy(successor, root.sign_exact(successor.signing_bytes()))
        subject = store.review_subject(published.identity)
        renewed = sign_acceptance(
            current=basis,
            selected=selected,
            authority=authority,
            expected_epoch=epoch,
            signer=reviewer,
            review_context=successor.identity,
        )
        prior_approval = record(store, reviewer, DecisionKind.APPROVE, 3, (blocker,))
        with pytest.raises(ContentError, match="required exact review is incomplete"):
            store.accept(b"accept", renewed)

        # Replace the reviewer's device while preserving their principal and the
        # earlier exact blocker. The replacement needs a fresh current approval.
        rotated = authority_epoch(
            root,
            REPO,
            1,
            epoch,
            sorted([[author.public_key, 1], [replacement.public_key, 6]]),
        )
        authority = verify_authority_bundle(
            repository=REPO, trusted_root=root.public_key, records=(genesis, rotated)
        )
        rotated_epoch = authority.heads[0]
        store.set_authority(root.public_key, (genesis, rotated))
        with pytest.raises(ContentError, match="current authority head changed"):
            store.accept(b"accept", renewed)
        roster = ReviewRoster(
            REPO,
            rotated_epoch,
            tuple(
                sorted(
                    (
                        (author.public_key, author_member),
                        (replacement.public_key, reviewer_member),
                    )
                )
            ),
        )
        current_policy = RequiredReview(successor.identity, roster, 1)
        store.set_review_policy(
            current_policy, root.sign_exact(current_policy.signing_bytes())
        )
        subject = store.review_subject(published.identity)
        with pytest.raises(ContentError, match="device"):
            record(store, reviewer, DecisionKind.APPROVE, 4, (blocker,))
        renewed = sign_acceptance(
            current=basis,
            selected=selected,
            authority=authority,
            expected_epoch=rotated_epoch,
            signer=replacement,
            review_context=current_policy.identity,
        )
        with pytest.raises(ContentError, match="required exact review is incomplete"):
            store.accept(b"accept", renewed)
        clearance = record(
            store, replacement, DecisionKind.CLEAR, 4, (blocker,), clears=blocker
        )
        record(
            store,
            replacement,
            DecisionKind.APPROVE,
            5,
            tuple(sorted((clearance, prior_approval), key=lambda item: item.raw)),
        )
        accepted = store.accept(b"accept", renewed)
        assert store.accepted() == accepted
        revoked = authority_epoch(
            root, REPO, 2, rotated_epoch, [[author.public_key, 1]]
        )
        store.set_authority(root.public_key, (genesis, rotated, revoked))
        assert store.accept(b"accept", renewed) == accepted
        with pytest.raises(ContentError, match="current authority epoch"):
            store.set_review_policy(policy, root.sign_exact(policy.signing_bytes()))
