"""Exercise isolated publication, exchange and exact acceptance across process death."""

import json
import signal
import subprocess
import sys
from dataclasses import replace

import pytest
from ed25519_fixture import authority_epoch, external_signer
from test_public_projection import state
from test_restore_executor_qualification import REPO, SPACE, attached
from yeokcham import content
from yeokcham.acceptance_reference import sign_acceptance
from yeokcham.authority_bundle import verify_authority_bundle
from yeokcham.candidate_reference import (
    BasisKind,
    SignedCandidate,
    TopicId,
    VerifiedBasis,
    VerifiedCandidate,
)
from yeokcham.errors import ContentError
from yeokcham.identities import RecordId
from yeokcham.object_files import StoreError
from yeokcham.public_projection import Selection
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
from yeokcham.signing_provider import ExternalEd25519Signer
from yeokcham.snapshot_packet import freeze_snapshot


def fail_if_called(_):
    raise AssertionError("durable replay asked the provider to sign")


def cli(path, *args, rc=0, profile="reference-workflow"):
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "yeokcham",
            "--profile",
            profile,
            "--store",
            str(path),
            "--repository",
            REPO.hex(),
            *map(str, args),
        ],
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == rc, (result.stdout, result.stderr)
    return json.loads(result.stdout or result.stderr)


def test_offline_exact_publication_and_acceptance_recover_original_keys(tmp_path):
    root = external_signer(tmp_path / "root.pem")
    author_path = tmp_path / "author.pem"
    author = external_signer(author_path)
    reviewer = external_signer(tmp_path / "reviewer.pem")
    genesis = authority_epoch(
        root, REPO, 0, None, sorted([[author.public_key, 1], [reviewer.public_key, 6]])
    )
    authority = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(genesis,)
    )
    epoch = authority.heads[0]
    snap, objects = state({b"base": (content.Mode.REGULAR, b"public base")})
    packet = freeze_snapshot(snap, objects.get)
    basis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"g" * 32), snap)
    args = {
        "topic": TopicId(b"t" * 16),
        "previous": None,
        "basis": basis,
        "selections": (Selection((b"shared",)),),
        "epoch": epoch,
        "author": author.public_key,
    }
    sender_root, recipient_root = tmp_path / "sender", tmp_path / "recipient"
    with (
        attached(sender_root, store_type=ReferenceWorkflowStore) as (
            sender,
            sender_path,
            work,
            _,
        ),
        attached(recipient_root, store_type=ReferenceWorkflowStore) as (
            recipient,
            recipient_path,
            untouched,
            _,
        ),
    ):
        sender.set_authority(root.public_key, (genesis,))
        sender.seed(basis, packet)
        epoch_file = tmp_path / "epoch"
        epoch_file.write_bytes(genesis)
        assert (
            cli(
                recipient_path,
                "workflow-pin-authority",
                root.public_key.hex(),
                epoch_file,
            )["status"]
            == "Pinned"
        )
        (untouched / "base").write_bytes(b"public base")
        recipient_base = recipient.save_attached(SPACE, b"seed")
        assert (
            cli(
                recipient_path,
                "workflow-seed",
                SPACE.hex(),
                "--save",
                recipient_base.capture.sequence,
                "--record",
                basis.record.hex(),
            )["state"]
            == basis.state.hex()
        )
        (work / "shared").write_bytes(b"chosen Save bytes")
        (work / "private").write_bytes(b"private bytes")
        saved = sender.save_attached(SPACE, b"saved")
        intended = sender.reserve(saved.capture, b"publish", **args)
        (work / "shared").write_bytes(b"unsaved continuation")
        assert sender.reserve(saved.capture, b"publish", **args) == intended
        reserved = cli(
            sender_path,
            "workflow-reserve",
            SPACE.hex(),
            "--key",
            "publish",
            "--save",
            saved.capture.sequence,
            "--topic",
            intended.topic.hex(),
            "--basis",
            basis.record.hex(),
            "--basis-state",
            basis.state.hex(),
            "--epoch",
            epoch.hex(),
            "--author",
            author.public_key.hex(),
            "--choose",
            "shared",
        )
        assert bytes.fromhex(reserved["signing_bytes_hex"]) == intended.signing_bytes()
        with pytest.raises(StoreError, match="original publication key differs"):
            sender.reserve(
                saved.capture,
                b"publish",
                **(args | {"selections": (Selection((b"private",)),)}),
            )

        worker = """
import os
import signal
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
from yeokcham.signing_provider import ExternalEd25519Signer
path, repo, space, private, public, cut = sys.argv[1:]
def sign(raw):
    with NamedTemporaryFile() as message:
        message.write(raw)
        message.flush()
        return subprocess.check_output([
            "openssl", "pkeyutl", "-sign", "-rawin", "-inkey", private, "-in", message.name
        ], timeout=10)
def interrupt(event):
    if event == cut:
        os.kill(os.getpid(), signal.SIGKILL)
with ReferenceWorkflowStore.open(Path(path), RepositoryId.from_hex(repo)) as sender:
    sender._metadata._event = interrupt
    sender.publish(WorkspaceId.from_hex(space), b"publish", ExternalEd25519Signer(bytes.fromhex(public), sign))
"""
        for cut in ("workflow-signed-before-commit", "workflow-publish-committed"):
            killed = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    worker,
                    str(sender_path),
                    REPO.hex(),
                    SPACE.hex(),
                    str(author_path),
                    author.public_key.hex(),
                    cut,
                ],
                capture_output=True,
                check=False,
                timeout=45,
            )
            assert killed.returncode == -signal.SIGKILL, killed.stderr
        with ReferenceWorkflowStore.open(sender_path, REPO) as reopened:
            signed = reopened.publish(
                SPACE,
                b"publish",
                ExternalEd25519Signer(author.public_key, fail_if_called),
            )
            assert signed.intent == intended
            offer = reopened.offer(signed.identity)
        assert SignedCandidate.decode(offer.candidate) == signed
        assert (
            cli(
                sender_path,
                "workflow-publish",
                SPACE.hex(),
                "--key",
                "publish",
                "--author",
                author.public_key.hex(),
                "--signature",
                tmp_path / "unavailable",
            )["record"]
            == signed.identity.hex()
        )
        assert all(b"private bytes" not in raw for _, raw in offer.packet.objects)
        option_key = "independent-option"
        detached = tmp_path / "option.sig"
        option = cli(
            sender_path,
            "workflow-reserve",
            SPACE.hex(),
            "--key",
            option_key,
            "--save",
            saved.capture.sequence,
            "--topic",
            TopicId(b"o" * 16).hex(),
            "--basis",
            basis.record.hex(),
            "--basis-state",
            basis.state.hex(),
            "--epoch",
            epoch.hex(),
            "--author",
            author.public_key.hex(),
            "--choose",
            "shared",
        )
        detached.write_bytes(bytes(64))
        publish_args = (
            "workflow-publish",
            SPACE.hex(),
            "--key",
            option_key,
            "--author",
            author.public_key.hex(),
            "--signature",
            detached,
        )
        assert cli(sender_path, *publish_args, rc=1)["code"] == "IntegrityFailure"
        detached.write_bytes(
            author.sign_exact(bytes.fromhex(option["signing_bytes_hex"]))
        )
        option_result = cli(sender_path, *publish_args)
        assert option_result["record"] != signed.identity.hex()
        assert option_result["state"] == signed.intent.state.hex()
        artifact = tmp_path / "transfer"
        exported = cli(sender_path, "workflow-offer", signed.identity.hex(), artifact)
        assert (
            cli(sender_path, "workflow-offer", signed.identity.hex(), artifact)
            == exported
        )
        partial = tmp_path / "truncated"
        partial.write_bytes(artifact.read_bytes()[:-1])
        incomplete = cli(recipient_path, "workflow-receive", partial, rc=1)
        assert incomplete["code"] == "InvalidEncoding"

        with pytest.raises(ContentError, match="capability profile"):
            recipient.receive(replace(offer, capabilities=b"other profile"))
        with pytest.raises(ContentError, match="missing object"):
            recipient.receive(
                replace(
                    offer,
                    packet=replace(offer.packet, objects=offer.packet.objects[1:]),
                )
            )
        assert (
            cli(recipient_path, "workflow-receive", artifact)["record"]
            == signed.identity.hex()
        )
        assert recipient.accepted() == basis
        with ReferenceWorkflowStore.open(recipient_path, REPO) as reopened:
            assert reopened.receive(offer) == signed.identity
            choice = sign_acceptance(
                current=basis,
                selected=VerifiedCandidate(
                    signed.identity, signed.intent, offer.packet
                ),
                authority=authority,
                expected_epoch=epoch,
                signer=reviewer,
            )

            def lose_ack(event):
                if event == "workflow-accept-committed":
                    raise OSError("lost fixture acknowledgement")

            reopened._metadata._event = lose_ack
            with pytest.raises(StoreError, match="UncertainCommit"):
                reopened.accept(b"accept", choice)
        with ReferenceWorkflowStore.open(recipient_path, REPO) as reopened:
            accepted = reopened.accept(b"accept", choice)
            assert reopened.accepted() == accepted
            assert accepted.state == signed.intent.state
            with pytest.raises(StoreError, match="original acceptance key"):
                reopened.accept(b"accept", replace(choice, signature=bytes(64)))
        selection = tmp_path / "selection"
        selection.write_bytes(choice.encode())
        assert cli(
            recipient_path, "workflow-accept", selection, "--key", "accept"
        ) == cli(recipient_path, "workflow-status")
        assert not (untouched / "shared").exists()
        tree = content.Verifier(dict(offer.packet.objects).get).snapshot(accepted.state)
        assert tree[(b"shared",)].data == b"chosen Save bytes"
        assert (work / "shared").read_bytes() == b"unsaved continuation"
