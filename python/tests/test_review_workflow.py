"""Qualify atomic current-review enforcement in a durable reference repository."""

import base64
import os
import shutil
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from ed25519_fixture import authority_epoch, external_signer
from test_public_projection import state
from test_reference_workflow import cli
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
from yeokcham.reference_acceptance import ComposedIntent, SignedComposition
from yeokcham.review_policy import DecisionKind, PrincipalId
from yeokcham.review_reference import ReviewRoster, ReviewStatement
from yeokcham.review_workflow_store import RequiredReview, ReviewWorkflowStore
from yeokcham.snapshot_packet import freeze_snapshot
from yeokcham.ssh_agent_signer import ssh_agent_signer


@pytest.mark.skipif(
    any(shutil.which(name) is None for name in ("ssh-agent", "ssh-add", "ssh-keygen")),
    reason="OpenSSH tools unavailable",
)
def test_review_policy_signs_with_protected_pinned_root_and_replays(tmp_path):
    key = tmp_path / "root"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "fixture-passphrase", "-f", key],
        check=True,
        timeout=20,
    )
    public = base64.b64decode(key.with_suffix(".pub").read_bytes().split()[1])[-32:]
    agent_unlock = tmp_path / "unlock"
    agent_unlock.write_text("#!/bin/sh\nprintf '%s\\n' fixture-passphrase\n")
    agent_unlock.chmod(0o700)
    with TemporaryDirectory(prefix="yc-policy-", dir="/tmp") as scratch:
        endpoint = Path(scratch) / "socket"
        agent = subprocess.Popen(
            ["ssh-agent", "-D", "-a", str(endpoint)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        env = os.environ | {
            "SSH_AUTH_SOCK": str(endpoint),
            "SSH_ASKPASS": str(agent_unlock),
            "SSH_ASKPASS_REQUIRE": "force",
        }
        try:
            deadline = time.monotonic() + 5
            while not endpoint.is_socket():
                assert agent.poll() is None and time.monotonic() < deadline
                time.sleep(0.01)
            subprocess.run(
                ["ssh-add", key],
                env=env,
                stdin=subprocess.DEVNULL,
                check=True,
                timeout=20,
            )
            root = ssh_agent_signer(endpoint, public)
            wire = authority_epoch(root, REPO, 0, None, [[public, 7]])
            epoch = verify_authority_bundle(
                repository=REPO, trusted_root=public, records=(wire,)
            ).heads[0]
            path = tmp_path / "repository"
            with ReviewWorkflowStore.initialize(path, REPO) as store:
                store.set_authority(public, (wire,))
            roster = ReviewRoster(REPO, epoch, ((public, PrincipalId(b"p" * 32)),))
            policy = RequiredReview(None, roster, 0)
            source = tmp_path / "policy"
            source.write_bytes(policy.signing_bytes())
            args = ("workflow-policy", source, "--signer-socket", endpoint)
            result = cli(path, *args, profile="reviewed-workflow")
            assert result["record"] == policy.identity.hex()
            subprocess.run(["ssh-add", "-D"], env=env, check=True, timeout=20)
            assert cli(path, *args, profile="reviewed-workflow") == result
            source.write_bytes(
                RequiredReview(policy.identity, roster, 1).signing_bytes()
            )
            error = cli(path, *args, profile="reviewed-workflow", rc=1)
            assert error["code"] == "Unavailable"
            with (
                ReviewWorkflowStore.open(path, REPO) as store,
                store._metadata._connection() as db,
            ):
                assert db.execute("SELECT id FROM workflow_policy").fetchall() == [
                    (policy.identity.raw,)
                ]
        finally:
            agent.terminate()
            agent.wait(timeout=10)


def test_required_review_binds_entire_composition_and_rechecks_at_commit(tmp_path):
    root, first, second, reviewer = (
        external_signer(tmp_path / f"{name}.pem")
        for name in ("root", "first", "second", "reviewer")
    )
    epoch_wire = authority_epoch(
        root,
        REPO,
        0,
        None,
        sorted(
            [[first.public_key, 1], [second.public_key, 1], [reviewer.public_key, 6]]
        ),
    )
    epoch = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(epoch_wire,)
    ).heads[0]
    roster = ReviewRoster(
        REPO,
        epoch,
        tuple(
            sorted(
                (signer.public_key, PrincipalId(label * 32))
                for label, signer in zip(
                    (b"a", b"b", b"r"), (first, second, reviewer), strict=True
                )
            )
        ),
    )
    policy = RequiredReview(None, roster, 1)
    base_id, objects = state({b"readme": (content.Mode.REGULAR, b"public")})
    base = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"b" * 32), base_id)
    with attached(tmp_path / "repo", store_type=ReviewWorkflowStore) as (
        store,
        path,
        work,
        _,
    ):
        store.set_authority(root.public_key, (epoch_wire,))
        store.seed(base, freeze_snapshot(base_id, objects.get))
        policy_path, signature_path = tmp_path / "policy", tmp_path / "policy.sig"
        policy_path.write_bytes(policy.signing_bytes())
        signature_path.write_bytes(root.sign_exact(policy.signing_bytes()))
        profile = "reviewed-workflow"
        assert (
            cli(
                path,
                "workflow-policy",
                policy_path,
                "--signature",
                signature_path,
                profile=profile,
            )["record"]
            == policy.identity.hex()
        )
        selected = []
        for entry, signer in ((b"a", first), (b"b", second)):
            (work / entry.decode()).write_bytes(entry)
            saved = store.save_attached(SPACE, entry)
            store.reserve(
                saved.capture,
                entry,
                topic=TopicId(entry * 16),
                previous=None,
                basis=base,
                selections=(Selection((entry,)),),
                epoch=epoch,
                author=signer.public_key,
            )
            selected.append(store.publish(SPACE, entry, signer).identity)
        selection = tuple(sorted(selected, key=lambda record: record.raw))
        exact, _ = state(
            {
                b"readme": (content.Mode.REGULAR, b"public"),
                b"a": (content.Mode.REGULAR, b"a"),
                b"b": (content.Mode.REGULAR, b"b"),
            }
        )
        intent = ComposedIntent(
            base, selection, exact, epoch, reviewer.public_key, policy.identity
        )
        signed = SignedComposition(intent, reviewer.sign_exact(intent.signing_bytes()))
        subject = store.composition_review_subject(selection)
        selectors = [
            value for record in selection for value in ("--select", record.hex())
        ]
        combined = cli(
            path,
            "workflow-status",
            *selectors,
            "--epoch",
            epoch.hex(),
            "--author",
            reviewer.public_key.hex(),
            profile=profile,
        )
        assert combined["review_request"] == subject.request.hex()
        assert combined["signing_bytes_hex"] == intent.signing_bytes().hex()
        assert subject == store.composition_review_subject(tuple(reversed(selection)))
        assert subject.authors == {PrincipalId(b"a" * 32), PrincipalId(b"b" * 32)}

        def decide(
            signer,
            decision=DecisionKind.APPROVE,
            serial=0,
            parents=(),
            *,
            recipient=store,
        ):
            statement = ReviewStatement(
                roster.identity, signer.public_key, subject, decision, serial, parents
            )
            return recipient.record_review(
                statement,
                signer.sign_exact(statement.signing_bytes()),
                selected=selection,
            )

        alone = ReviewStatement(
            roster.identity,
            reviewer.public_key,
            store.review_subject(selected[0]),
            DecisionKind.APPROVE,
            0,
            (),
        )
        store.record_review(alone, reviewer.sign_exact(alone.signing_bytes()))
        decide(first)
        decide(second)
        with pytest.raises(ContentError, match="required exact review is incomplete"):
            store.accept(b"take", signed)
        review_signature = tmp_path / "review.sig"
        review_args = (
            "workflow-review",
            "approve",
            "--author",
            reviewer.public_key.hex(),
            *selectors,
        )
        preview = cli(path, *review_args, profile=profile)
        review_signature.write_bytes(
            reviewer.sign_exact(bytes.fromhex(preview["signing_bytes_hex"]))
        )
        approval = RecordId.from_hex(
            cli(
                path,
                *review_args,
                "--signature",
                review_signature,
                profile=profile,
            )["record"]
        )
        missing = replace(intent, review_context=None)
        with pytest.raises(ContentError, match="current review context"):
            store.accept(
                b"take",
                SignedComposition(
                    missing, reviewer.sign_exact(missing.signing_bytes())
                ),
            )
        withdrawal = None

        def race(event):
            nonlocal withdrawal
            if event == "workflow-compose-before-requalify":
                with ReviewWorkflowStore.open(path, REPO) as other:
                    withdrawal = decide(
                        reviewer, DecisionKind.WITHDRAW, 1, (approval,), recipient=other
                    )

        store._metadata.fault = race
        with pytest.raises(StoreError, match="review policy or decisions changed"):
            store.accept(b"take", signed)
        assert store.accepted() == base and withdrawal is not None
        store._metadata.fault = None
        with pytest.raises(ContentError, match="required exact review is incomplete"):
            store.accept(b"take", signed)
        decide(reviewer, serial=2, parents=(withdrawal,))
        exact_wire, exact_sig = tmp_path / "accept", tmp_path / "accept.sig"
        exact_wire.write_bytes(intent.signing_bytes())
        exact_sig.write_bytes(signed.signature)
        reply = cli(
            path,
            "workflow-accept",
            exact_wire,
            "--signature",
            exact_sig,
            "--key",
            "take",
            profile=profile,
        )
        result = store.accepted()
        assert reply["record"] == result.record.hex()
        assert result.state == exact
        assert store.accept(b"take", signed) == result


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
