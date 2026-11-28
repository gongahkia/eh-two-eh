"""Qualify established clone and divergence with real durable peer records."""

import signal
import subprocess
import sys
from dataclasses import replace

import pytest
from ed25519_fixture import authority_epoch, external_signer
from test_public_projection import state
from test_reference_workflow import cli
from test_restore_executor_qualification import REPO, SPACE, attached
from yeokcham import content
from yeokcham.acceptance_reference import AcceptanceIntent, SignedAcceptance
from yeokcham.authority_bundle import verify_authority_bundle
from yeokcham.candidate_reference import BasisKind, TopicId, VerifiedBasis
from yeokcham.errors import ContentError
from yeokcham.identities import RecordId, SnapshotId, WorkspaceId
from yeokcham.object_files import StoreError
from yeokcham.public_projection import Selection
from yeokcham.reference_acceptance import ComposedIntent, SignedComposition
from yeokcham.reference_history_io import read_history, write_history
from yeokcham.reference_reconcile import ReconcileIntent, SignedReconciliation
from yeokcham.reference_workflow_store import ReferenceWorkflowStore, _ComposedMetadata
from yeokcham.signing_provider import ExternalEd25519Signer
from yeokcham.snapshot_packet import freeze_snapshot


class EstablishedStore(ReferenceWorkflowStore):
    """Create the previous format and use the normal writer to export it."""

    @classmethod
    def initialize(cls, path, repository, *, timeout=1):
        return cls(_ComposedMetadata.initialize(path, repository, timeout=timeout))


_WORKER = """
import os, signal, sys
from pathlib import Path
from yeokcham.authority_bundle import EpochId
from yeokcham.identities import RecordId, RepositoryId, WorkspaceId
from yeokcham.reference_history_io import read_history
from yeokcham.reference_reconcile import SignedReconciliation
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
path, repo, source, event, *args = sys.argv[1:]
with ReferenceWorkflowStore.open(Path(path), RepositoryId.from_hex(repo)) as store:
    def interrupt(name):
        if name == event:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata.fault = interrupt
    if len(args) == 1:
        store.capture_checkout(WorkspaceId.from_hex(source), RecordId.from_hex(args[0]))
    elif args:
        root, record, epoch = args
        store.receive_history(read_history(Path(source)), root=bytes.fromhex(root),
                              record=RecordId.from_hex(record), epoch=EpochId.from_hex(epoch))
    else:
        store.accept(b"join", SignedReconciliation.decode_if_reconcile(Path(source).read_bytes()))
"""


def interrupt(path, source, event, *args):
    child = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            _WORKER,
            str(path),
            REPO.hex(),
            str(source),
            event,
            *args,
        ],
        capture_output=True,
        check=False,
        timeout=40,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr


@pytest.mark.parametrize("scenario", ["disjoint", "conflict", "equal"])
def test_established_history_clone_and_explicit_all_head_reconciliation(
    tmp_path, scenario
):
    root, signer = (
        external_signer(tmp_path / f"{name}.pem") for name in ("root", "member")
    )
    wire = authority_epoch(root, REPO, 0, None, [[signer.public_key, 7]])
    epoch = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(wire,)
    ).heads[0]
    start, objects = state(
        {
            b"left": (content.Mode.REGULAR, b"initial left"),
            b"right": (content.Mode.REGULAR, b"initial right"),
        }
    )
    genesis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"g" * 32), start)
    packet = freeze_snapshot(start, objects.get)

    def signed_edit(store, work, parent, name, data, label):
        (work / name).write_bytes(data)
        saved = store.save_attached(SPACE, b"save-" + label)
        store.reserve(
            saved.capture,
            label,
            topic=TopicId(label * 16),
            previous=None,
            basis=parent,
            selections=(Selection((name.encode(),)),),
            epoch=epoch,
            author=signer.public_key,
        )
        candidate = store.publish(SPACE, label, signer)
        intent = AcceptanceIntent(
            parent, candidate.identity, candidate.intent.state, epoch, signer.public_key
        )
        return SignedAcceptance(intent, signer.sign_exact(intent.signing_bytes()))

    with attached(tmp_path / "legacy", store_type=EstablishedStore) as (
        legacy,
        legacy_path,
        work,
        _,
    ):
        legacy.set_authority(root.public_key, (wire,))
        legacy.seed(genesis, packet)
        (work / "never-export").write_bytes(b"only this private Space knows")
        a1 = legacy.accept(
            b"a1", signed_edit(legacy, work, genesis, "left", b"left was edited", b"a")
        )
        # An established branch has a real accepted ancestor, aside from genesis.
        later = signed_edit(legacy, work, a1, "more", b"later work", b"m")
        if scenario == "disjoint":
            extra = signed_edit(legacy, work, a1, "extra", b"from another Topic", b"e")
            ids = sorted(
                (later.intent.selected, extra.intent.selected),
                key=lambda item: item.raw,
            )
            status = cli(
                legacy_path,
                "workflow-status",
                *(flag for item in ids for flag in ("--select", item.hex())),
                "--epoch",
                epoch.hex(),
                "--author",
                signer.public_key.hex(),
            )
            intent = ComposedIntent.decode(bytes.fromhex(status["signing_bytes_hex"]))
            a2 = legacy.accept(
                b"a2",
                SignedComposition(intent, signer.sign_exact(intent.signing_bytes())),
            )
        else:
            a2 = legacy.accept(b"a2", later)
        legacy_pack = legacy.offer_history(a2.record, signer)
        assert all(
            b"only this private Space knows" not in raw
            for _, raw in legacy_pack.packet.objects
        )
        assert (
            (legacy_path / "FORMAT")
            .read_bytes()
            .startswith(_ComposedMetadata._marker_prefix)
        )
    archive = tmp_path / "advanced"
    write_history(archive, legacy_pack)
    write_history(archive, legacy_pack)
    assert read_history(archive) == legacy_pack

    def args(offer):
        return (
            "--history",
            "--record",
            offer.checkpoint.current.hex(),
            "--root",
            root.public_key.hex(),
            "--epoch",
            epoch.hex(),
        )

    with attached(tmp_path / "other", store_type=ReferenceWorkflowStore) as (
        right,
        _,
        right_work,
        _,
    ):
        right.set_authority(root.public_key, (wire,))
        right.seed(genesis, packet)
        name = "right" if scenario == "disjoint" else "left"
        data = b"left was edited" if scenario == "equal" else b"peer edit"
        b1 = right.accept(
            b"b1", signed_edit(right, right_work, genesis, name, data, b"b")
        )
        if scenario == "equal":
            b1 = right.accept(
                b"b2", signed_edit(right, right_work, b1, "more", b"later work", b"n")
            )
            assert b1.state == a2.state and b1.record != a2.record
        other = right.offer_history(b1.record, signer)
    other_path = tmp_path / "sibling"
    write_history(other_path, other)

    with attached(tmp_path / "clone", store_type=ReferenceWorkflowStore) as (
        peer,
        path,
        local,
        _,
    ):
        (local / "personal").write_bytes(b"keep local bytes")
        own_save = peer.save_attached(SPACE, b"keep").capture
        with pytest.raises(ContentError, match="missing exact history dependency"):
            peer.receive_history(
                replace(legacy_pack, controls=legacy_pack.controls[1:]),
                root=root.public_key,
                record=a2.record,
                epoch=epoch,
            )
        if scenario == "disjoint":
            with pytest.raises(ContentError, match="signature"):
                peer.receive_history(
                    replace(legacy_pack, signature=b"x" * 64),
                    root=root.public_key,
                    record=a2.record,
                    epoch=epoch,
                )
            pins = (root.public_key.hex(), a2.record.hex(), epoch.hex())
            for event, found in (
                ("workflow-history-before-commit", 0),
                ("workflow-history-committed", 1),
            ):
                interrupt(path, archive, event, *pins)
                with peer._metadata._connection(read_only=False) as db:
                    assert db.execute(
                        "SELECT count(*) FROM workflow_branch"
                    ).fetchone() == (found,)
                    assert db.execute(
                        "SELECT count(*) FROM workflow_authority"
                    ).fetchone() == (found,)
        receipt = cli(path, "workflow-receive", archive, *args(legacy_pack))
        assert receipt["record"] == a2.record.hex() and receipt["heads"] == [
            a2.record.hex()
        ]
        assert peer.workspace(SPACE).cursor == own_save
        assert peer.accepted() == a2
        if scenario == "disjoint":
            checkout = WorkspaceId(b"c" * 16).hex()
            target = tmp_path / "checkout"

            def plan(space, record):
                return (
                    "copy-out-plan",
                    space,
                    "--key",
                    "checkout",
                    "--record",
                    record.hex(),
                    "--destination",
                    target,
                )

            assert (
                cli(path, *plan(SPACE.hex(), a2.record), rc=1)["code"]
                == "RequestMismatch"
            )
            request = plan(checkout, a2.record)
            for cut, binding, saved in (
                ("workflow-checkout-before-commit", 0, 0),
                ("workflow-checkout-committed", 1, 0),
                ("completion-before-commit", 1, 0),
                ("completion-committed", 1, 1),
            ):
                interrupt(path, checkout, cut, a2.record.hex())
                with peer._metadata._connection(read_only=False) as db:
                    assert db.execute(
                        "SELECT count(*) FROM workflow_checkout WHERE space=?",
                        (bytes.fromhex(checkout),),
                    ).fetchone() == (binding,)
                    assert db.execute(
                        "SELECT count(*) FROM save WHERE space=?",
                        (bytes.fromhex(checkout),),
                    ).fetchone() == (saved,)
                assert not target.exists()
            prepared = cli(path, *request)
            assert cli(path, *request) == prepared and not target.exists()
            assert (
                cli(path, *plan(checkout, a1.record), rc=1)["code"] == "RequestMismatch"
            )
            copy = (
                "copy-out",
                checkout,
                "--key",
                "checkout",
                "--plan",
                prepared["plan"],
            )
            result = cli(path, *copy)
            assert result["status"] == "Done" and cli(path, *copy) == result
            assert {item.name for item in target.iterdir()} == {
                "left",
                "right",
                "more",
                "extra",
            }
            assert (target / "extra").read_bytes() == b"from another Topic"
            assert peer.workspace(SPACE).cursor == own_save

            def receive_while_signing(message):
                assert (
                    peer.receive_history(
                        other, root=root.public_key, record=b1.record, epoch=epoch
                    ).current
                    == a2
                )
                return signer.sign_exact(message)

            with pytest.raises(StoreError, match="history changed while signing"):
                peer.offer_history(
                    a2.record,
                    ExternalEd25519Signer(signer.public_key, receive_while_signing),
                )
        assert (
            cli(path, "workflow-receive", other_path, *args(other))["record"]
            == a2.record.hex()
        )
        diverged = cli(path, "workflow-status")
        assert diverged["status"] == "Diverged"
        assert diverged["heads"] == sorted([a2.record.hex(), b1.record.hex()])
        pending = signed_edit(peer, local, a2, "pending", b"separate publication", b"p")
        with pytest.raises(ContentError, match="require explicit reconciliation"):
            peer.accept(b"ordinary", pending)
        assert (
            cli(path, "workflow-status", "--select", pending.intent.selected.hex())[
                "status"
            ]
            == "ChoiceRequired"
        )
        preview_args = (
            "workflow-status",
            "--reconcile",
            "--epoch",
            epoch.hex(),
            "--author",
            signer.public_key.hex(),
        )
        preview = cli(path, *preview_args)
        if scenario == "conflict":
            assert preview["status"] == "Conflicted" and preview["conflicts"] == [
                {"path": "left", "path_hex": "6c656674"}
            ]
            assert "signing_bytes_hex" not in preview
            preview = cli(path, *preview_args, "--choose", f"left={b1.record.hex()}")
        assert preview["status"] == "Ready"
        intent = ReconcileIntent.decode_if_reconcile(
            bytes.fromhex(preview["signing_bytes_hex"])
        )
        assert intent is not None
        bad = replace(intent, heads=(a2.record,), choices=())
        with pytest.raises((StoreError, ContentError), match="head"):
            peer.accept(
                b"join",
                SignedReconciliation(bad, signer.sign_exact(bad.signing_bytes())),
            )
        sealed = SignedReconciliation(intent, signer.sign_exact(intent.signing_bytes()))
        staged = tmp_path / "join"
        staged.write_bytes(sealed.encode())
        if scenario == "disjoint":
            interrupt(path, staged, "workflow-reconcile-before-commit")
            # A writable opener recovers the SQLite rollback journal.
            with ReferenceWorkflowStore.open(path, REPO) as recovered:
                assert recovered.accepted() == a2
                with recovered._metadata._connection(read_only=False) as db:
                    assert [
                        raw.hex()
                        for (raw,) in db.execute(
                            "SELECT record FROM workflow_head ORDER BY record"
                        )
                    ] == diverged["heads"]
            interrupt(path, staged, "workflow-reconcile-committed")
        accepted = cli(path, "workflow-accept", staged, "--key", "join")
        assert cli(path, "workflow-accept", staged, "--key", "join") == accepted
        assert (
            cli(path, "workflow-receive", other_path, *args(other))["record"]
            == accepted["record"]
        )
        assert (local / "personal").read_bytes() == b"keep local bytes"
        chosen = content.Verifier(peer._metadata._files.read).snapshot(
            SnapshotId.from_hex(accepted["state"])
        )
        expected_paths = {(b"left",), (b"right",), (b"more",)}
        if scenario == "disjoint":
            expected_paths.add((b"extra",))
        assert set(chosen) == expected_paths
        expected_left = b"peer edit" if scenario == "conflict" else b"left was edited"
        expected_right = b"peer edit" if scenario == "disjoint" else b"initial right"
        assert (
            chosen[(b"left",)].data == expected_left
            and chosen[(b"right",)].data == expected_right
        )
        assert chosen[(b"more",)].data == b"later work"
        joined = peer.offer_history(RecordId.from_hex(accepted["record"]), signer)
        assert pending.intent.selected not in {row.identity for row in joined.controls}

    with ReferenceWorkflowStore.initialize(tmp_path / "after-merge", REPO) as reopened:
        result = reopened.receive_history(
            joined, root=root.public_key, record=joined.checkpoint.current, epoch=epoch
        )
        assert result.current.record.hex() == accepted["record"]
        assert result.heads == (result.current.record,)
