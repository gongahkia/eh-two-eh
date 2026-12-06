"""Use a received exact record as the first Save of a managed Space."""

import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from ed25519_fixture import authority_epoch, external_signer
from test_public_projection import state
from test_reference_workflow import cli
from test_restore_executor_qualification import REPO, SPACE
from yeokcham import content, restore_stage
from yeokcham.attachment_control import AttachmentToken
from yeokcham.authority_bundle import verify_authority_bundle
from yeokcham.candidate_reference import BasisKind, VerifiedBasis
from yeokcham.identities import RecordId, WorkspaceId
from yeokcham.object_files import StoreError
from yeokcham.reference_history_io import write_history
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
from yeokcham.snapshot_packet import freeze_snapshot


def test_managed_checkout_replays_after_publication_and_preserves_work(tmp_path):
    root, member = (external_signer(tmp_path / name) for name in ("root", "member"))
    authority = authority_epoch(root, REPO, 0, None, [[member.public_key, 7]])
    epoch = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(authority,)
    ).heads[0]
    start, objects = state(
        {
            b"regular": (content.Mode.REGULAR, b"cloned bytes"),
            b"empty": {},
            b"script": (content.Mode.EXECUTABLE, b"#!/bin/sh\n"),
            b"link": (content.Mode.SYMLINK, b"regular"),
        }
    )
    basis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"g" * 32), start)
    pack = tmp_path / "offer"
    with ReferenceWorkflowStore.initialize(tmp_path / "source", REPO) as source:
        source.set_authority(root.public_key, (authority,))
        source.seed(basis, freeze_snapshot(start, objects.get))
        write_history(pack, source.offer_history(basis.record, member))
    store = tmp_path / "recipient"
    cli(store, "init")
    cli(
        store,
        "workflow-receive",
        pack,
        "--history",
        "--root",
        root.public_key.hex(),
        "--record",
        basis.record.hex(),
        "--epoch",
        epoch.hex(),
    )
    parent, staging = tmp_path / "work", tmp_path / "stage"
    for directory in (parent, staging):
        directory.mkdir(mode=0o700)
    live = parent / "clone"
    token = "71" * 16
    args = (
        "attach",
        SPACE.hex(),
        "--parent",
        parent,
        "--staging",
        staging,
        "--leaf",
        live.name,
        "--token",
        token,
        "--key",
        "checkout",
        "--record",
        basis.record.hex(),
    )
    child = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import os, signal, sys
from pathlib import Path
from yeokcham.attachment_control import AttachmentToken
from yeokcham.identities import RecordId, RepositoryId, WorkspaceId
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
path, repo, space, record, parent, staging, token, cut = sys.argv[1:]
with ReferenceWorkflowStore.open(Path(path), RepositoryId.from_hex(repo)) as store:
    def interrupt(name):
        if name == cut:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata.fault = interrupt
    store.attach_checkout(WorkspaceId.from_hex(space), RecordId.from_hex(record),
                          parent=Path(parent), staging=Path(staging), leaf=b'clone',
                          key=b'checkout', token=AttachmentToken.from_hex(token))
""",
            str(store),
            REPO.hex(),
            SPACE.hex(),
            basis.record.hex(),
            str(parent),
            str(staging),
            token,
            "attachment-seed-published",
        ],
        capture_output=True,
        check=False,
        timeout=40,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    assert (live / "regular").read_bytes() == b"cloned bytes"
    assert (
        cli(store, "save", SPACE.hex(), "--key", "early", rc=1)["code"]
        == "RecoveryRequired"
    )
    (live / "regular").write_bytes(b"altered data")
    assert cli(store, *args, rc=1)["code"] == "RecoveryRequired"
    assert (live / "regular").read_bytes() == b"altered data"
    (live / "regular").write_bytes(b"cloned bytes")
    receipt = cli(store, *args)
    assert receipt["status"] == "Attached" and cli(store, *args) == receipt
    assert cli(store, "history", SPACE.hex())["saves"] == [
        {"save": 0, "parent": None, "state": start.hex()}
    ]
    assert (live / "empty").is_dir() and (live / "script").stat().st_mode & 0o100
    assert (live / "link").readlink().name == "regular"
    cli(store, "managed-register", SPACE.hex())
    (live / "regular").write_bytes(b"new private work")
    assert cli(store, "save", SPACE.hex(), "--key", "edit")["save"] == 1
    assert cli(store, *args) == receipt
    assert (live / "regular").read_bytes() == b"new private work"

    foreign = parent / "existing"
    foreign.mkdir()
    (foreign / "foreign").write_bytes(b"preserve")
    occupied = list(args)
    occupied[1] = WorkspaceId(b"t" * 16).hex()
    occupied[occupied.index("--leaf") + 1] = foreign.name
    occupied[occupied.index("--token") + 1] = "72" * 16
    assert cli(store, *occupied, rc=1)["code"] == "RecoveryRequired"
    assert list(foreign.iterdir()) == [foreign / "foreign"]
    assert (foreign / "foreign").read_bytes() == b"preserve"


def test_private_checkout_stage_fences_adoption_before_copying_files(
    tmp_path, monkeypatch
):
    stage, other_stage, projects = (
        tmp_path / name for name in ("stage", "other-stage", "projects")
    )
    for directory in (stage, other_stage, projects):
        directory.mkdir(mode=0o700)
    independent = projects / "independent"
    independent.mkdir(mode=0o700)
    (independent / "ordinary").write_bytes(b"independent work")
    snapshot, objects = state({b"file": (content.Mode.REGULAR, b"checkout contents")})
    basis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"g" * 32), snapshot)
    source, competing = tmp_path / "source", tmp_path / "competing"
    with ReferenceWorkflowStore.initialize(source, REPO) as store:
        store.seed(basis, freeze_snapshot(snapshot, objects.get))
    with ReferenceWorkflowStore.initialize(competing, REPO):
        pass
    waiting, release = Event(), Event()
    copy = restore_stage._write_entry
    token = AttachmentToken(b"t" * 16)

    def blocked_copy(*args):
        if not waiting.is_set():
            waiting.set()
            assert release.wait(30)
        return copy(*args)

    monkeypatch.setattr(restore_stage, "_write_entry", blocked_copy)

    def checkout():
        with ReferenceWorkflowStore.open(source, REPO) as store:
            return store.attach_checkout(
                SPACE,
                basis.record,
                parent=projects,
                staging=stage,
                leaf=b"checkout",
                key=b"checkout",
                token=token,
            )

    def adopt(root):
        with ReferenceWorkflowStore.open(competing, REPO) as store:
            store.register_workspace(SPACE)
            return store.adopt(
                SPACE,
                parent=root.parent,
                staging=other_stage,
                leaf=root.name.encode(),
                key=b"adopt",
                token=AttachmentToken(b"a" * 16),
            )

    with ThreadPoolExecutor(max_workers=2) as runner:
        first = runner.submit(checkout)
        try:
            assert waiting.wait(15)
            staged = stage / token.hex()
            assert [entry.name for entry in staged.iterdir()] == [".yeokcham-v2"]
            with pytest.raises(StoreError, match="RecoveryRequired"):
                runner.submit(adopt, staged).result(timeout=15)
            runner.submit(adopt, independent).result(timeout=15)
            assert (independent / ".yeokcham-v2").is_dir()
        finally:
            release.set()
        first.result(timeout=15)
    assert (projects / "checkout" / "file").read_bytes() == b"checkout contents"
