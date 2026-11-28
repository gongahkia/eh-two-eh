"""Exact composition walks revision bases and older accepted ancestry."""

from ed25519_fixture import authority_epoch, external_signer
from test_public_projection import state
from test_reference_workflow import cli
from test_restore_executor_qualification import REPO, SPACE, attached
from yeokcham import content
from yeokcham.acceptance_reference import AcceptanceIntent
from yeokcham.authority_bundle import verify_authority_bundle
from yeokcham.candidate_reference import BasisKind, TopicId, VerifiedBasis
from yeokcham.identities import RecordId
from yeokcham.public_projection import Selection
from yeokcham.reference_acceptance import ComposedIntent
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
from yeokcham.snapshot_packet import freeze_snapshot


def test_compose_evolved_revision_and_an_older_accepted_base(tmp_path):
    root = external_signer(tmp_path / "root")
    signer = external_signer(tmp_path / "author")
    signed_epoch = authority_epoch(root, REPO, 0, None, [[signer.public_key, 7]])
    epoch = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(signed_epoch,)
    ).heads[0]
    start, objects = state({b"baseline": (content.Mode.REGULAR, b"original")})
    genesis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"g" * 32), start)
    with attached(tmp_path / "source", store_type=ReferenceWorkflowStore) as (
        store,
        path,
        work,
        _,
    ):
        store.set_authority(root.public_key, (signed_epoch,))
        store.seed(genesis, freeze_snapshot(start, objects.get))

        def publish(name, key, topic, basis, previous=None):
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
                author=signer.public_key,
            )
            return store.publish(SPACE, key, signer)

        first = publish(b"first", b"first", b"e", genesis)
        revision = VerifiedBasis(
            REPO, BasisKind.REVISION, first.identity, first.intent.state
        )
        evolved = publish(b"evolved", b"evolved", b"e", revision, first.identity)
        old = publish(b"older", b"older", b"o", genesis)
        pending = publish(b"unselected", b"unselected", b"u", genesis)
        picked = publish(b"accepted", b"accepted", b"a", genesis)
        current = store.accept_intent(
            b"advance",
            AcceptanceIntent(
                genesis, picked.identity, picked.intent.state, epoch, signer.public_key
            ),
            signer,
        )
        new = publish(b"current", b"current", b"c", current)
        preview = cli(
            path,
            "workflow-status",
            "--select",
            evolved.identity.hex(),
            "--select",
            old.identity.hex(),
            "--select",
            new.identity.hex(),
            "--epoch",
            epoch.hex(),
            "--author",
            signer.public_key.hex(),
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
        accepted = store.accept_intent(b"join", selected, signer)
        assert (
            accepted.state == expected
            and store.accept_intent(b"join", selected, signer) == accepted
        )
        staged = {}
        offer = store.offer_incremental(accepted.record, signer, staged.__setitem__)
        assert pending.identity not in {row.identity for row in offer.controls}
        assert first.identity in {row.identity for row in offer.controls}
        with ReferenceWorkflowStore.initialize(tmp_path / "peer", REPO) as peer:
            receipt = peer.receive_incremental(
                offer,
                staged.get,
                root=root.public_key,
                record=accepted.record,
                epoch=epoch,
            )
            assert receipt.current == accepted
