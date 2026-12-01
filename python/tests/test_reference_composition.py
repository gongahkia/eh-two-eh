"""Qualify one exact selection across independent Spaces and process death."""

import signal
import subprocess
import sys
import time
from dataclasses import replace

import pytest
from agent_composition_fixture import WORKLOADS
from ed25519_fixture import authority_epoch, external_signer
from test_public_projection import state
from test_reference_workflow import cli, fail_if_called
from test_restore_executor_qualification import REPO, SPACE, attached
from yeokcham import content
from yeokcham.authority_bundle import verify_authority_bundle
from yeokcham.candidate_reference import BasisKind, TopicId, VerifiedBasis
from yeokcham.errors import ContentError
from yeokcham.identities import RecordId
from yeokcham.reference_acceptance import ComposedIntent, SignedComposition
from yeokcham.reference_offer_io import read_offer
from yeokcham.reference_workflow_store import ReferenceWorkflowStore, _Metadata
from yeokcham.signing_provider import ExternalEd25519Signer
from yeokcham.snapshot_packet import freeze_snapshot


@pytest.mark.parametrize("workload", WORKLOADS)
def test_composed_acceptance_is_exact_atomic_and_keeps_private_work(tmp_path, workload):
    root, reviewer, *authors = (
        external_signer(tmp_path / f"{name}.pem")
        for name in ("root", "reviewer", "one", "two", "three")
    )
    grants = sorted([[reviewer.public_key, 6], *([a.public_key, 1] for a in authors)])
    auth = authority_epoch(root, REPO, 0, None, grants)
    epoch = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(auth,)
    ).heads[0]
    starter = b"\x00base"
    selected_binary = b"\x00selected"
    variant_binary = b"\x00unselected alternative"
    snap, objects = state(
        {
            b"shared": (content.Mode.REGULAR, workload.base),
            b"payload": (content.Mode.REGULAR, starter),
        }
    )
    basis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"p" * 32), snap)
    packet = freeze_snapshot(snap, objects.get)
    ids = []
    offers = []
    workspaces = []
    edits = (workload.left, workload.right, workload.conflicting)
    for number, (author, data) in enumerate(zip(authors, edits, strict=True)):
        with attached(
            tmp_path / f"sender-{number}", store_type=ReferenceWorkflowStore
        ) as (sender, sender_path, work, _):
            sender.set_authority(root.public_key, (auth,))
            sender.seed(basis, packet)
            (work / "shared").write_bytes(data)
            binary = (selected_binary, starter, variant_binary)[number]
            (work / "payload").write_bytes(binary)
            secret = f"private payload of Space {number}".encode()
            (work / "private").write_bytes(secret)
            saved = cli(sender_path, "save", SPACE.hex(), "--key", "save")
            key = "publish"
            intent = cli(
                sender_path,
                "workflow-reserve",
                SPACE.hex(),
                "--key",
                key,
                "--save",
                saved["save"],
                "--topic",
                TopicId(bytes([number + 1]) * 16).hex(),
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
                "--choose",
                "payload",
            )
            signature = tmp_path / f"signature-{number}"
            signature.write_bytes(
                author.sign_exact(bytes.fromhex(intent["signing_bytes_hex"]))
            )
            candidate = cli(
                sender_path,
                "workflow-publish",
                SPACE.hex(),
                "--key",
                key,
                "--author",
                author.public_key.hex(),
                "--signature",
                signature,
            )
            path = tmp_path / f"offer-{number}"
            assert (
                cli(sender_path, "workflow-offer", candidate["record"], path)["status"]
                == "Offered"
            )
            offer = read_offer(path)
            assert all(secret not in raw for _, raw in offer.packet.objects)
            assert (work / "private").read_bytes() == secret
            assert sender.accepted() == basis
            ids.append(RecordId.from_hex(candidate["record"]))
            offers.append(path)
            workspaces.append(work)

    with attached(tmp_path / "recipient", store_type=ReferenceWorkflowStore) as (
        recipient,
        repo_path,
        work,
        _,
    ):
        recipient.set_authority(root.public_key, (auth,))
        recipient.seed(basis, packet)
        (work / "private").write_bytes(b"receiver's later private work")
        for offered, identity in zip(offers, ids, strict=True):
            assert (
                cli(repo_path, "workflow-receive", offered)["record"] == identity.hex()
            )

        def preview(*items, sign=False, output=None, rc=0):
            return cli(
                repo_path,
                "workflow-status",
                *(arg for item in items for arg in ("--select", item.hex())),
                *(
                    ("--author", reviewer.public_key.hex(), "--epoch", epoch.hex())
                    if sign
                    else ()
                ),
                *(("--write-intent", output) if output else ()),
                rc=rc,
            )

        started = time.monotonic()
        conflict = preview(ids[0], ids[2], sign=True)
        assert conflict["status"] == "Conflicted"
        assert conflict["conflicts"] == [[b"payload".hex()], [b"shared".hex()]]
        assert "signing_bytes_hex" not in conflict
        assert recipient.accepted() == basis
        valid = preview(ids[0], ids[1], sign=True)
        preview_seconds = time.monotonic() - started
        assert valid["status"] == "Ready"
        assert preview(ids[1], ids[0], sign=True) == valid
        exact, _ = state(
            {
                b"shared": (content.Mode.REGULAR, workload.merged),
                b"payload": (content.Mode.REGULAR, selected_binary),
            }
        )
        assert valid["state"] == exact.hex()
        assert valid["changes"] == [
            {"path": name, "path_hex": name.encode().hex()}
            for name in ("payload", "shared")
        ]
        assert valid["selected"] == sorted(item.hex() for item in ids[:2])
        assert ids[2].hex() not in valid["selected"]
        intent = bytes.fromhex(valid["signing_bytes_hex"])
        intent_file = tmp_path / "intent"
        signature_file = tmp_path / "signature"
        conflict_file = tmp_path / "unresolved"
        preview(ids[0], ids[2], sign=True, output=conflict_file)
        assert not conflict_file.exists()
        for _ in range(2):
            assert preview(ids[0], ids[1], sign=True, output=intent_file)[
                "intent_file"
            ] == str(intent_file)
        assert intent_file.read_bytes() == intent
        assert (
            preview(ids[0], sign=True, output=intent_file, rc=1)["code"]
            == "IntegrityFailure"
        )
        assert intent_file.read_bytes() == intent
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
        with pytest.raises(ContentError, match="signing intent differs"):
            recipient.accept_intent(
                b"accept",
                replace(signed.intent, result=basis.state),
                ExternalEd25519Signer(reviewer.public_key, fail_if_called),
            )
        signed_file = tmp_path / "signed"
        signed_file.write_bytes(signed.encode())

    worker = """
import os, signal, sys
from pathlib import Path
from yeokcham.identities import RepositoryId
from yeokcham.reference_acceptance import SignedComposition
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
from yeokcham.signing_provider import ExternalEd25519Signer
base, repo, source, cut = sys.argv[1:]
def fault(event):
    if event == cut:
        os.kill(os.getpid(), signal.SIGKILL)
with ReferenceWorkflowStore.open(Path(base), RepositoryId.from_hex(repo)) as store:
    store._metadata.fault = fault
    signed = SignedComposition.decode_if_composed(Path(source).read_bytes())
    store.accept_intent(b"accept", signed.intent, ExternalEd25519Signer(
        signed.intent.author, lambda _: signed.signature))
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
                assert list(installed) == [(b"payload",), (b"shared",)]
                assert installed[(b"shared",)].data == workload.merged
                assert installed[(b"payload",)].data == selected_binary

    assert cli(repo_path, *accept_args)["record"] == current.record.hex()
    assert (
        cli(
            repo_path,
            "workflow-accept",
            intent_file,
            "--key",
            "accept",
            "--signer-socket",
            tmp_path / "unavailable-signing-socket",
        )["record"]
        == current.record.hex()
    )
    assert (
        cli(repo_path, "workflow-accept", signed_file, "--key", "other", rc=1)["code"]
        == "Stale"
    )
    assert (work / "private").read_bytes() == b"receiver's later private work"
    assert not (work / "shared").exists()
    assert (workspaces[2] / "payload").read_bytes() == variant_binary
    assert (workspaces[2] / "shared").read_bytes() == workload.conflicting
    print(f"Yeokcham previews including CLI and validation: {preview_seconds:.3f}s")


def test_predecessor_reference_profile_is_still_admitted(tmp_path):
    path = tmp_path / "legacy"
    with _Metadata.initialize(path, REPO):
        pass
    with ReferenceWorkflowStore.open(path, REPO) as opened:
        assert opened._metadata.profile == _Metadata.profile
    assert cli(path, "workflow-status", rc=1)["code"] == "Unavailable"
