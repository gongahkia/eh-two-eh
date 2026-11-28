"""Exact composition walks revision bases and older accepted ancestry."""

import pytest
from ed25519_fixture import authority_epoch, external_signer
from test_public_projection import state
from test_reference_workflow import cli
from test_restore_executor_qualification import REPO, SPACE, attached
from yeokcham import content
from yeokcham.acceptance_reference import AcceptanceIntent
from yeokcham.authority_bundle import verify_authority_bundle
from yeokcham.candidate_reference import BasisKind, TopicId, VerifiedBasis
from yeokcham.governed_workflow_store import GovernedWorkflowStore
from yeokcham.identities import RecordId
from yeokcham.public_projection import Selection
from yeokcham.reference_acceptance import ComposedIntent
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
from yeokcham.review_policy import DecisionKind, PrincipalId
from yeokcham.review_reference import ReviewRoster, ReviewStatement
from yeokcham.review_workflow_store import RequiredReview
from yeokcham.snapshot_packet import freeze_snapshot


@pytest.mark.parametrize("governed", [False, True], ids=["plain", "governed"])
def test_compose_evolved_revision_and_an_older_accepted_base(tmp_path, governed):
    root = external_signer(tmp_path / "root")
    signer = external_signer(tmp_path / "author")
    reviewer = external_signer(tmp_path / "reviewer") if governed else signer
    grants = {signer.public_key: 7, reviewer.public_key: 7}
    signed_epoch = authority_epoch(
        root, REPO, 0, None, [[key, value] for key, value in sorted(grants.items())]
    )
    epoch = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(signed_epoch,)
    ).heads[0]
    start, objects = state({b"baseline": (content.Mode.REGULAR, b"original")})
    genesis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"g" * 32), start)
    store_type = GovernedWorkflowStore if governed else ReferenceWorkflowStore
    profile = "governed-workflow" if governed else "reference-workflow"
    with attached(tmp_path / "source", store_type=store_type) as (
        store,
        path,
        work,
        _,
    ):
        store.set_authority(root.public_key, (signed_epoch,))
        store.seed(genesis, freeze_snapshot(start, objects.get))
        pins = {}
        context = None
        if governed:
            roster = ReviewRoster(
                REPO,
                epoch,
                tuple(
                    sorted(
                        [
                            (signer.public_key, PrincipalId(b"a" * 32)),
                            (reviewer.public_key, PrincipalId(b"r" * 32)),
                        ]
                    )
                ),
            )
            policy = RequiredReview(None, roster, 0)
            store.set_review_policy(policy, root.sign_exact(policy.signing_bytes()))

        def publish(name, key, topic, basis, previous=None, *, author=signer):
            (work / name.decode()).write_bytes(name)
            saved = store.save_attached(SPACE, key)
            store.reserve(
                saved.capture,
                key,
                topic=TopicId(topic * 16),
                previous=previous,
                basis=basis,
                selections=(Selection((name,)),),
                epoch=epoch,
                author=author.public_key,
            )
            return store.publish(SPACE, key, author)

        first = publish(b"first", b"first", b"e", genesis)
        revision = VerifiedBasis(
            REPO, BasisKind.REVISION, first.identity, first.intent.state
        )
        evolved = publish(b"evolved", b"evolved", b"e", revision, first.identity)
        old = publish(b"older", b"older", b"o", genesis)
        pending = publish(b"unselected", b"unselected", b"u", genesis)
        picked = publish(b"accepted", b"accepted", b"a", genesis)
        if governed:
            _, context = store.acceptance_review_context(
                (picked.identity,), expected_parent=genesis
            )
        current = store.accept_intent(
            b"advance",
            AcceptanceIntent(
                genesis,
                picked.identity,
                picked.intent.state,
                epoch,
                reviewer.public_key,
                review_context=context,
            ),
            reviewer,
        )
        new = publish(b"current", b"current", b"c", current)
        ids = (evolved.identity, old.identity, new.identity)
        if governed:
            active = RequiredReview(policy.identity, roster, 1)
            store.set_review_policy(active, root.sign_exact(active.signing_bytes()))
            pins = {"policy": active.identity}
            hidden = publish(b"hidden", b"hidden", b"h", genesis, author=reviewer)
            dependent = publish(
                b"dependent",
                b"dependent",
                b"h",
                VerifiedBasis(
                    REPO, BasisKind.REVISION, hidden.identity, hidden.intent.state
                ),
                hidden.identity,
            )
            error = cli(
                path,
                "workflow-status",
                "--select",
                dependent.identity.hex(),
                "--select",
                new.identity.hex(),
                profile=profile,
                rc=1,
            )
            assert "contributor outside the selected authors" in error["error"]
            subject, _ = store.review_material(ids)
            assert subject.authors == {PrincipalId(b"a" * 32)}
            approval = ReviewStatement(
                roster.identity,
                reviewer.public_key,
                subject,
                DecisionKind.APPROVE,
                0,
                (),
            )
            store.record_review(
                approval, reviewer.sign_exact(approval.signing_bytes()), selected=ids
            )
        preview = cli(
            path,
            "workflow-status",
            *(value for identity in ids for value in ("--select", identity.hex())),
            "--epoch",
            epoch.hex(),
            "--author",
            reviewer.public_key.hex(),
            profile=profile,
        )
        expected, _ = state(
            {
                name: (content.Mode.REGULAR, name)
                for name in (b"accepted", b"first", b"evolved", b"older", b"current")
            }
            | {b"baseline": (content.Mode.REGULAR, b"original")}
        )
        assert preview["status"] == "Ready" and preview["state"] == expected.hex()
        selected = ComposedIntent.decode(bytes.fromhex(preview["signing_bytes_hex"]))
        accepted = store.accept_intent(b"join", selected, reviewer)
        assert (
            accepted.state == expected
            and store.accept_intent(b"join", selected, reviewer) == accepted
        )
        staged = {}
        offer = store.offer_incremental(accepted.record, reviewer, staged.__setitem__)
        assert pending.identity not in {row.identity for row in offer.controls}
        assert first.identity in {row.identity for row in offer.controls}
        with store_type.initialize(tmp_path / "peer", REPO) as peer:
            receipt = peer.receive_incremental(
                offer,
                staged.get,
                root=root.public_key,
                record=accepted.record,
                epoch=epoch,
                **pins,
            )
            assert receipt.current == accepted
