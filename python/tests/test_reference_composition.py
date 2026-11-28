"""Qualify one exact selection across independent Spaces and process death."""

import signal
import subprocess
import sys

from ed25519_fixture import authority_epoch, external_signer
from test_public_projection import state
from test_reference_workflow import cli
from test_restore_executor_qualification import REPO, SPACE, attached
from yeokcham import content
from yeokcham.authority_bundle import verify_authority_bundle
from yeokcham.candidate_reference import BasisKind, TopicId, VerifiedBasis
from yeokcham.identities import RecordId
from yeokcham.public_projection import Selection
from yeokcham.reference_acceptance import ComposedIntent, SignedComposition
from yeokcham.reference_workflow_store import ReferenceWorkflowStore, _Metadata
from yeokcham.snapshot_packet import freeze_snapshot


def test_composed_acceptance_is_exact_atomic_and_keeps_private_work(tmp_path):
    root, reviewer, *authors = (
        external_signer(tmp_path / f"{name}.pem")
        for name in ("root", "reviewer", "one", "two", "three")
    )
    grants = sorted([[reviewer.public_key, 6], *([a.public_key, 1] for a in authors)])
    auth = authority_epoch(root, REPO, 0, None, grants)
    epoch = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(auth,)
    ).heads[0]
    snap, objects = state({b"shared": (content.Mode.REGULAR, b"left=0\nright=0\n")})
    basis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"p" * 32), snap)
    packet = freeze_snapshot(snap, objects.get)
    ids = []
    offers = []
    for number, (author, data) in enumerate(
        zip(
            authors,
            (b"left=1\nright=0\n", b"left=0\nright=2\n", b"left=3\nright=0\n"),
            strict=True,
        )
    ):
        with attached(
            tmp_path / f"sender-{number}", store_type=ReferenceWorkflowStore
        ) as (sender, _, work, _):
            sender.set_authority(root.public_key, (auth,))
            sender.seed(basis, packet)
            (work / "shared").write_bytes(data)
            secret = f"private payload of Space {number}".encode()
            (work / "private").write_bytes(secret)
            saved = sender.save_attached(SPACE, b"work")
            key = b"publish"
            sender.reserve(
                saved.capture,
                key,
                topic=TopicId(bytes([number + 1]) * 16),
                previous=None,
                basis=basis,
                selections=(Selection((b"shared",)),),
                epoch=epoch,
                author=author.public_key,
            )
            candidate = sender.publish(SPACE, key, author)
            offer = sender.offer(candidate.identity)
            assert all(secret not in raw for _, raw in offer.packet.objects)
            assert (work / "private").read_bytes() == secret
            assert sender.accepted() == basis
            ids.append(candidate.identity)
            offers.append(offer)

    with attached(tmp_path / "recipient", store_type=ReferenceWorkflowStore) as (
        recipient,
        repo_path,
        work,
        _,
    ):
        recipient.set_authority(root.public_key, (auth,))
        recipient.seed(basis, packet)
        (work / "private").write_bytes(b"receiver's later private work")
        for offered in offers:
            recipient.receive(offered)

        def preview(*items, sign=False):
            return cli(
                repo_path,
                "workflow-status",
                *(arg for item in items for arg in ("--select", item.hex())),
                *(
                    ("--author", reviewer.public_key.hex(), "--epoch", epoch.hex())
                    if sign
                    else ()
                ),
            )

        conflict = preview(ids[0], ids[2], sign=True)
        assert conflict["status"] == "Conflicted"
        assert conflict["conflicts"] == [[b"shared".hex()]]
        assert "signing_bytes_hex" not in conflict
        assert recipient.accepted() == basis
        valid = preview(ids[0], ids[1], sign=True)
        assert valid["status"] == "Ready"
        assert preview(ids[1], ids[0], sign=True) == valid
        exact, _ = state({b"shared": (content.Mode.REGULAR, b"left=1\nright=2\n")})
        assert valid["state"] == exact.hex()
        assert valid["selected"] == sorted(item.hex() for item in ids[:2])
        assert ids[2].hex() not in valid["selected"]
        intent = bytes.fromhex(valid["signing_bytes_hex"])
        intent_file = tmp_path / "intent"
        signature_file = tmp_path / "signature"
        intent_file.write_bytes(intent)
        accept_args = (
            "workflow-accept",
            intent_file,
            "--signature",
            signature_file,
            "--key",
            "accept",
        )
        signature_file.write_bytes(bytes(64))
        assert cli(repo_path, *accept_args, rc=1)["code"] == "IntegrityFailure"
        signature_file.write_bytes(reviewer.sign_exact(intent))
        signed = SignedComposition(
            ComposedIntent.decode(intent), signature_file.read_bytes()
        )
        signed_file = tmp_path / "signed"
        signed_file.write_bytes(signed.encode())

    worker = """
import os, signal, sys
from pathlib import Path
from yeokcham.identities import RepositoryId
from yeokcham.reference_acceptance import SignedComposition
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
base, repo, source, cut = sys.argv[1:]
def fault(event):
    if event == cut:
        os.kill(os.getpid(), signal.SIGKILL)
with ReferenceWorkflowStore.open(Path(base), RepositoryId.from_hex(repo)) as store:
    store._metadata.fault = fault
    store.accept(b"accept", SignedComposition.decode_if_composed(Path(source).read_bytes()))
"""
    for cut in ("workflow-compose-before-commit", "workflow-compose-committed"):
        killed = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                worker,
                str(repo_path),
                REPO.hex(),
                str(signed_file),
                cut,
            ],
            check=False,
            capture_output=True,
            timeout=30,
        )
        assert killed.returncode == -signal.SIGKILL, killed.stderr
        with ReferenceWorkflowStore.open(repo_path, REPO) as reopened:
            current = reopened.accepted()
            with reopened._metadata._connection(read_only=False) as db:
                rows = db.execute(
                    "SELECT candidate FROM workflow_composed_selection"
                ).fetchall()
            if cut == "workflow-compose-before-commit":
                assert current == basis
                assert rows == []
            else:
                assert current.state == exact and current != basis
                assert {row[0] for row in rows} == {item.raw for item in ids[:2]}
                installed = content.Verifier(reopened._metadata._files.read).snapshot(
                    current.state
                )
                assert list(installed) == [(b"shared",)]
                assert installed[(b"shared",)].data == b"left=1\nright=2\n"

    assert cli(repo_path, *accept_args)["record"] == current.record.hex()
    assert (
        cli(repo_path, "workflow-accept", signed_file, "--key", "other", rc=1)["code"]
        == "Stale"
    )
    assert (work / "private").read_bytes() == b"receiver's later private work"
    assert not (work / "shared").exists()


def test_predecessor_reference_profile_is_still_admitted(tmp_path):
    path = tmp_path / "legacy"
    with _Metadata.initialize(path, REPO):
        pass
    with ReferenceWorkflowStore.open(path, REPO) as opened:
        assert opened._metadata.profile == _Metadata.profile
    assert cli(path, "workflow-status", rc=1)["code"] == "Unavailable"
