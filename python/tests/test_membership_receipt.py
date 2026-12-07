"""Exercise authenticated membership delivery from a disconnected teammate."""

import json
from contextlib import ExitStack
from dataclasses import replace

import pytest
from ed25519_fixture import external_signer
from test_team_conflict_pilot import Peer, clone, identity
from yeokcham.archive_image import archive_image
from yeokcham.clone_reference import CloneReference
from yeokcham.errors import ContentError
from yeokcham.governed_workflow_store import GovernedWorkflowStore
from yeokcham.identities import RepositoryId
from yeokcham.membership_receipt import MembershipReceipt
from yeokcham.membership_receipt_store import record_receipt


def test_offline_peer_confirms_exact_membership(tmp_path):
    with ExitStack() as signers:
        reviewer_key, reviewer_socket = identity(tmp_path / "r", signers)
        publisher_key, publisher_socket = identity(tmp_path / "p", signers)
        extra, _ = identity(tmp_path / "e", signers)
        parent = tmp_path / "operator"
        parent.mkdir(mode=0o700)
        work = parent / "project"
        work.mkdir()
        operator = Peer(
            work, tmp_path / "operator-state", reviewer_key, reviewer_socket
        )
        operator.command("init")
        operator.command(
            "team",
            "init",
            "--publisher",
            publisher_key,
            "--reviewer",
            reviewer_key,
            "--signer-socket",
            reviewer_socket,
        )
        invitation = tmp_path / "initial"
        original = operator.command("invite", invitation, *operator.sign)["clone_trust"]
        peer = clone(
            tmp_path, "offline", invitation, original, publisher_key, publisher_socket
        )
        note = peer.work / "private.txt"
        note.write_bytes(b"Unsubmitted shift notes.\n")
        before = peer.command("history")
        older = tmp_path / "older.receipt"
        peer.command("team", "acknowledge", older, "--trust", original, *peer.sign)

        for action in ("add", "revoke"):
            operator.command(
                "team",
                action,
                "--publisher",
                extra,
                "--signer-socket",
                reviewer_socket,
            )
        latest = tmp_path / "latest"
        current = operator.command("invite", latest, *operator.sign)["clone_trust"]
        trust_file = tmp_path / "latest.trust"
        trust_file.write_text(current + "\n")
        trust = ("--trust-file", trust_file)
        receipt = tmp_path / "received.receipt"
        missing = operator.command("team", "receipts")
        assert not any(member["confirmed"] for member in missing["members"])
        error = peer.refuse("team", "acknowledge", receipt, *trust, *peer.sign)
        assert b"receive the exact invitation" in error.stderr and not receipt.exists()

        received = peer.command("receive", latest, *trust)
        ack = ("team", "acknowledge", receipt, *trust, *peer.sign)
        written = peer.command(*ack)
        assert written["epoch"] == received["authority_epoch"]
        assert written["policy"] == received["policy"]
        assert peer.command(*ack) == written
        assert (
            peer.command("history") == before
            and note.read_bytes() == b"Unsubmitted shift notes.\n"
        )

        stale = operator.command("team", "record-receipt", older)
        assert stale["status"] == "MembershipReceiptRecorded" and not stale["current"]
        assert operator.command("team", "receipts") == missing
        tampered = tmp_path / "tampered.receipt"
        wire = receipt.read_bytes()
        tampered.write_bytes(wire[:-1] + bytes([wire[-1] ^ 1]))
        denied = operator.refuse("team", "record-receipt", tampered)
        assert json.loads(denied.stderr)["code"] == "IntegrityFailure"
        assert operator.command("team", "receipts") == missing

        record = ("team", "record-receipt", receipt)
        assert operator.command(*record) == {
            "status": "MembershipReceiptRecorded",
            "current": True,
            **{field: written[field] for field in ("epoch", "policy", "peer")},
        }
        assert operator.command(*record)["status"] == "MembershipReceiptUnchanged"
        confirmed = operator.command("team", "receipts")
        assert [
            member["peer"] for member in confirmed["members"] if member["confirmed"]
        ] == [written["peer"]]


def test_membership_receipts_reuse_admitted_store_and_archive_schema(tmp_path):
    repo = RepositoryId(b"r" * 32)
    operator, peer, outsider = (
        external_signer(tmp_path / name)
        for name in ("reviewer", "publisher", "outsider")
    )
    with GovernedWorkflowStore.initialize(tmp_path / "store", repo) as store:
        basis, policy = store.initialize_team(
            peer.public_key, operator.public_key, operator
        )
        pins = CloneReference(
            repo,
            operator.public_key,
            policy.roster.epoch,
            basis.record,
            policy.identity,
        )
        invalid = MembershipReceipt.sign(
            repo, pins.root, pins.epoch, pins.policy, outsider
        )
        with pytest.raises(ContentError, match="outside the exact membership"):
            record_receipt(store, invalid.encode())
        valid = MembershipReceipt.sign(repo, pins.root, pins.epoch, pins.policy, peer)
        for changed in (
            replace(valid, root=b"0" * 32),
            replace(valid, repository=RepositoryId(b"0" * 32)),
        ):
            with pytest.raises(
                ContentError, match="differs from the verified repository"
            ):
                record_receipt(store, changed.encode())
        assert record_receipt(store, valid.encode()) == (valid, True, True)
        assert record_receipt(store, valid.encode()) == (valid, True, False)
        with store._metadata._connection() as db:
            image = db.serialize()
        with archive_image(image, repo) as (db, _):
            assert db.execute("SELECT wire FROM membership_receipt").fetchall() == [
                (valid.encode(),)
            ]
