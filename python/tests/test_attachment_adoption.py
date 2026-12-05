"""Qualify in-place adoption without changing existing working files."""

import json
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Event

import pytest
from test_public_projection import state
from test_reference_workflow import cli
from test_restore_executor_qualification import REPO, SPACE
from yeokcham import attachment_adoption, content
from yeokcham.reference_workflow_store import ReferenceWorkflowStore


@dataclass(frozen=True)
class Adoption:
    store: Path
    root: Path
    staging: Path

    def args(self):
        return (
            "attach",
            SPACE.hex(),
            "--adopt",
            "--parent",
            self.root.parent,
            "--leaf",
            self.root.name,
            "--staging",
            self.staging,
            "--key",
            "adopt",
            "--token",
            "7a" * 16,
        )


def new_adoption(tmp_path, root, name):
    staging, store = tmp_path / f"{name}-staging", tmp_path / f"{name}-store"
    staging.mkdir(mode=0o700)
    cli(store, "init")
    return Adoption(store, root, staging)


def interrupt(request, until):
    child = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import os, signal, sys
from pathlib import Path
from yeokcham.attachment_control import AttachmentToken
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
path, repo, space, root, staging, until = sys.argv[1:]
with ReferenceWorkflowStore.open(Path(path), RepositoryId.from_hex(repo)) as store:
    def fault(event):
        if event == until:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata.fault = fault
    space, root = WorkspaceId.from_hex(space), Path(root)
    store.register_workspace(space)
    store.adopt(space, parent=root.parent, leaf=os.fsencode(root.name), staging=Path(staging),
                key=b'adopt', token=AttachmentToken.from_hex('7a' * 16))
""",
            str(request.store),
            REPO.hex(),
            SPACE.hex(),
            str(request.root),
            str(request.staging),
            until,
        ],
        capture_output=True,
        check=False,
        timeout=40,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr


def test_adoption_replays_publication_and_preserves_directory_identity(tmp_path):
    parent = tmp_path / "live"
    parent.mkdir(mode=0o700)
    work = parent / "adopted"
    work.mkdir(mode=0o755)
    original = work / "original"
    original.write_bytes(b"first original bytes")
    original.chmod(0o640)
    (work / ".git").mkdir()
    (work / ".git" / "config").write_bytes(b"preserved repository metadata")
    (work / "link").symlink_to("original")
    at_root, at_file = work.stat(), original.stat()
    request = new_adoption(tmp_path, work, "main")
    interrupt(request, "attachment-claim-committed")
    assert not (work / ".yeokcham-v2").exists()
    displaced = parent / "displaced"
    work.rename(displaced)
    work.mkdir(mode=0o755)
    (work / "original").write_bytes(b"foreign bytes")
    assert cli(request.store, *request.args(), rc=1)["code"] == "RecoveryRequired"
    assert (work / "original").read_bytes() == b"foreign bytes"
    assert not (work / ".yeokcham-v2").exists()
    work.rename(parent / "foreign")
    displaced.rename(work)
    interrupt(request, "attachment-seal-committed")
    assert not (work / ".yeokcham-v2").exists()
    assert (request.staging / ("7a" * 16) / "attachment.cbor").is_file()
    interrupt(request, "attachment-adoption-published")
    assert (work / ".yeokcham-v2").is_dir()
    assert (
        cli(request.store, "save", SPACE.hex(), "--key", "too-early", rc=1)["code"]
        == "RecoveryRequired"
    )
    original.write_bytes(b"changed before activation")
    assert cli(request.store, *request.args(), rc=1)["code"] == "RecoveryRequired"
    assert original.read_bytes() == b"changed before activation"
    original.write_bytes(b"first original bytes")
    interrupt(request, "completion-committed")
    assert (
        cli(request.store, "save", SPACE.hex(), "--key", "not-active", rc=1)["code"]
        == "RecoveryRequired"
    )
    result = cli(request.store, *request.args())
    assert result["status"] == "Attached"
    history = cli(request.store, "history", SPACE.hex())
    assert history["cursor"] == 0 and len(history["saves"]) == 1
    assert cli(request.store, "save", SPACE.hex(), "--key", "no-change")["save"] == 0
    assert (work.stat().st_ino, work.stat().st_mode) == (
        at_root.st_ino,
        at_root.st_mode,
    )
    assert (original.stat().st_ino, original.stat().st_mode) == (
        at_file.st_ino,
        at_file.st_mode,
    )
    assert (work / ".git" / "config").read_bytes() == b"preserved repository metadata"
    assert (work / "link").readlink() == Path("original")
    cli(request.store, "managed-register", SPACE.hex())
    with ReferenceWorkflowStore.open(request.store, REPO) as store:
        assert store.enroll_rebind(SPACE).hex() == result["seal"]
    original.write_bytes(b"edited after activation")
    assert cli(request.store, "save", SPACE.hex(), "--key", "edit")["save"] == 1
    assert cli(request.store, *request.args()) == result
    assert original.read_bytes() == b"edited after activation"
    other = new_adoption(tmp_path, work, "other")
    assert cli(other.store, *other.args(), rc=1)["code"] == "RecoveryRequired"

    pending_root = parent / "unclaimed"
    pending_root.mkdir(mode=0o700)
    pending = new_adoption(tmp_path, pending_root, "pending")
    snapshot, objects = state(
        {b"retained": (content.Mode.REGULAR, b"pending private Save")}
    )
    with ReferenceWorkflowStore.open(pending.store, REPO) as store:
        preimage = store.register_workspace(SPACE)

        def cut(event):
            if event == "pending-committed":
                raise RuntimeError("pending Save")

        store._metadata.fault = cut
        with pytest.raises(RuntimeError, match="pending Save"):
            store._metadata.append_capture(
                SPACE, snapshot, objects.get, expected=preimage, key=b"private"
            )
    assert cli(pending.store, *pending.args(), rc=1)["code"] == "RequestMismatch"
    assert list(pending_root.iterdir()) == []


@pytest.mark.parametrize("placement", ["same-root", "nested-race", "child-first"])
def test_two_stores_cannot_adopt_overlapping_roots(tmp_path, placement):
    parent = tmp_path / "live"
    parent.mkdir(mode=0o700)
    outer = parent / "outer"
    outer.mkdir(mode=0o700)
    hidden = outer / "hidden"
    hidden.mkdir(mode=0o700)
    (outer / ".yeokchamignore").write_bytes(b"hidden/\n")
    (hidden / "data").write_bytes(b"keep ignored bytes")
    first = new_adoption(tmp_path, outer, "first")
    second = new_adoption(
        tmp_path, outer if placement == "same-root" else hidden, "second"
    )

    def run(item):
        command = [
            sys.executable,
            "-B",
            "-m",
            "yeokcham",
            "--profile",
            "reference-workflow",
            "--store",
            str(item.store),
            "--repository",
            REPO.hex(),
            *map(str, item.args()),
        ]
        return subprocess.run(command, check=False, capture_output=True, timeout=30)

    if placement == "child-first":
        child = run(second)
        assert child.returncode == 0, child
        results = [run(first), child]
    else:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(run, (first, second)))
    assert sorted(result.returncode for result in results) == [0, 1], results
    loser = next(result for result in results if result.returncode)
    assert json.loads(loser.stderr)["code"] == "RecoveryRequired"
    assert (hidden / "data").read_bytes() == b"keep ignored bytes"
    assert sum((root / ".yeokcham-v2").exists() for root in (outer, hidden)) == 1
    for request, result in zip((first, second), results, strict=True):
        with ReferenceWorkflowStore.open(request.store, REPO) as store:
            cursor = store._metadata.workspace(SPACE).cursor
            assert (cursor is not None) == (result.returncode == 0)


def test_preparing_one_adoption_does_not_block_an_unrelated_project(
    tmp_path, monkeypatch
):
    parent = tmp_path / "projects"
    parent.mkdir(mode=0o700)
    slow, fast = parent / "slow", parent / "fast"
    for root in (slow, fast):
        root.mkdir(mode=0o700)
        (root / "file").write_text(root.name)
    waiting, release = Event(), Event()
    original = attachment_adoption._survey

    @contextmanager
    def survey(metadata, parent, leaf, root_key, seal=None):
        with original(metadata, parent, leaf, root_key, seal) as observed:
            if leaf == b"slow" and not waiting.is_set():
                waiting.set()
                assert release.wait(30)
            yield observed

    monkeypatch.setattr(attachment_adoption, "_survey", survey)
    slow_adoption = new_adoption(tmp_path, slow, "prep-slow")
    fast_adoption = new_adoption(tmp_path, fast, "prep-fast")

    def run(item):
        with ReferenceWorkflowStore.open(item.store, REPO) as store:
            store.register_workspace(SPACE)
            return store.adopt(
                SPACE,
                parent=item.root.parent,
                staging=item.staging,
                leaf=item.root.name.encode(),
                key=b"adopt",
                token=attachment_adoption.AttachmentToken(b"s" * 16),
            )

    with ThreadPoolExecutor(max_workers=2) as runner:
        first = runner.submit(run, slow_adoption)
        try:
            assert waiting.wait(15)
            runner.submit(run, fast_adoption).result(timeout=15)
            assert (fast / ".yeokcham-v2").is_dir()
            assert not (slow / ".yeokcham-v2").exists()
        finally:
            release.set()
        first.result(timeout=15)
