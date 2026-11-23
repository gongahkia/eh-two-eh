"""Verify locator cleanup through native placement and SQLite receipts."""

import signal
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
import test_copy_out_applying_store as applying
import test_copy_out_completed_store as completion
import test_copy_out_prepared_store as prepared
import test_copy_out_stage_store as stages
import test_restore_plan_store as saves
from yeokcham.copy_out_cleanup_store import (
    CleanedCopyOut,
    CopyOutCleanupReader,
    CopyOutCleanupStore,
    DeferredCopyOutCleanup,
)
from yeokcham.errors import ContentError
from yeokcham.object_files import StoreError

REPO, SPACE, KEY = stages.REPO, stages.SPACE, stages.KEY
probe = stages.probe


@pytest.fixture
def source(tmp_path):
    with completion.ready(tmp_path, "rich", store_type=CopyOutCleanupStore) as data:
        yield data


def clean(store, recorded):
    return store.clean_copy_out(SPACE, key=KEY, plan=recorded.identity)


def retained(path, staged):
    return path / "staging" / "copy-out" / ("locator-" + staged.claim.token.hex())


def test_cleanup_waits_for_done_and_replays_after_later_output_changes(source):
    store, path, live, dest, _, recorded, staged, _, proof = source
    with pytest.raises(ContentError, match="needs Done"):
        clean(store, recorded)
    completion.commit(store, recorded)
    with pytest.raises(ContentError, match="needs Done"):
        clean(store, recorded)
    done = completion.complete(store, recorded)
    (dest / "f").write_bytes(b"later output")
    (dest / ".git").mkdir()
    before = stages.inventory(dest)
    locator = stages.locator(dest)
    identity = prepared.identities(locator.parent)
    current = store.workspace(SPACE)
    assert clean(store, recorded) == CleanedCopyOut(done)
    assert not locator.parent.exists()
    assert prepared.identities(retained(path, staged)) == identity
    assert (retained(path, staged) / "claim.cbor").read_bytes() == staged.claim.encode()
    assert stages.inventory(dest) == before
    assert store.workspace(SPACE) == current
    assert (live / "f").read_bytes() == b"later live work"
    completion.assert_owner(path, recorded, staged, completed=True)
    dest.rename(dest.with_name("later output location"))
    assert clean(store, recorded) == CleanedCopyOut(done)
    with CopyOutCleanupReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_cleanup(SPACE, KEY) == CleanedCopyOut(done)
        assert reader.inspect_copy_out_materialized(SPACE, KEY) == proof
    with closing(saves.connect(path)) as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("UPDATE copy_out_cleanup SET token=token")
        with pytest.raises(sqlite3.IntegrityError, match="retained"):
            db.execute("DELETE FROM copy_out_cleanup")


@pytest.mark.parametrize(
    "change", ("child", "after-check", "marker", "parent", "slot", "missing")
)
def test_cleanup_defers_and_preserves_unexpected_entries(source, change):
    store, path, _, dest, _, recorded, staged, _, _ = source
    completion.commit(store, recorded)
    done = completion.complete(store, recorded)
    locator = stages.locator(dest)
    if change == "child":
        (locator.parent / "later").write_bytes(b"keep later")
    elif change == "after-check":

        def event(name):
            if name == "copy-out-cleanup-before-move":
                (locator.parent / "later").write_bytes(b"keep later")

        store._metadata.fault = event
    elif change == "marker":
        locator.rename(locator.with_name("earlier"))
        locator.write_bytes(staged.claim.encode())
        locator.chmod(0o400)
    elif change == "parent":
        moved = dest.parent.with_name("earlier")
        dest.parent.rename(moved)
        dest.parent.mkdir()
        dest.mkdir()
        locator = stages.locator(moved / dest.name)
    elif change == "slot":
        retained(path, staged).mkdir(mode=0o700)
        (retained(path, staged) / "foreign").write_bytes(b"keep foreign slot")
    else:
        locator.parent.rename(locator.parent.with_name("earlier control"))
        locator = locator.parent.with_name("earlier control") / locator.name
    assert isinstance(clean(store, recorded), DeferredCopyOutCleanup)
    store._metadata.fault = None
    assert locator.read_bytes() == staged.claim.encode()
    if change in ("child", "after-check"):
        assert (locator.parent / "later").read_bytes() == b"keep later"
    if change == "slot":
        assert (retained(path, staged) / "foreign").read_bytes() == b"keep foreign slot"
    else:
        assert not retained(path, staged).exists()
    with CopyOutCleanupReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_cleanup(SPACE, KEY) is None
        assert reader.inspect_copy_out_completed(SPACE, KEY) == done


_WORKER = """
from pathlib import Path
import os
import signal
import sys
from yeokcham.copy_out_cleanup_store import CopyOutCleanupStore
from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.identities import RepositoryId, WorkspaceId
with CopyOutCleanupStore.open(Path(sys.argv[1]), RepositoryId(b'r'*32), timeout=5) as store:
    def stop(event):
        if event == sys.argv[3]:
            if sys.argv[4] == "journal":
                os.environ["M1B1_FAULT_FILE"] = str(Path(sys.argv[1]) / "metadata.sqlite3-journal")
                os.environ["M1B1_FAULT_MODE"] = "kill-sync"
            else:
                os.kill(os.getpid(), signal.SIGKILL)
    store._metadata.fault = stop
    store.clean_copy_out(WorkspaceId(b'w'*16), key=b'original copy-out',
                         plan=CopyOutPlanId.from_hex(sys.argv[2]))
"""


@pytest.mark.parametrize(
    "boundary,moved,recorded_cleanup,journal",
    (
        ("before-move", False, False, False),
        ("moved", True, False, False),
        ("retention-synced", True, False, False),
        ("output-synced", True, False, False),
        ("verified", True, False, False),
        ("before-commit", True, False, False),
        ("before-commit", True, False, True),
        ("committed", True, True, False),
    ),
)
def test_cleanup_interruption_recovers_exact_owned_pair(
    source, tmp_path, probe, boundary, moved, recorded_cleanup, journal
):
    store, path, _, dest, _, recorded, staged, _, _ = source
    completion.commit(store, recorded)
    done = completion.complete(store, recorded)
    locator = stages.locator(dest)
    initial = prepared.identities(locator.parent)
    before = stages.inventory(dest)
    child = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            _WORKER,
            str(path),
            recorded.identity.hex(),
            "copy-out-cleanup-" + boundary,
            "journal" if journal else "event",
        ],
        check=False,
        capture_output=True,
        timeout=30,
        env=applying.fault_environment(tmp_path, probe, "kill-sync")
        if journal
        else None,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    if journal:
        assert b"SIGKILL at SQLite sync" in child.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            CopyOutCleanupReader.open(path, REPO)
    assert locator.parent.exists() is (not moved)
    assert retained(path, staged).exists() is moved
    with CopyOutCleanupStore.open(path, REPO), closing(saves.connect(path)) as db:
        assert (
            bool(db.execute("SELECT * FROM copy_out_cleanup").fetchall())
            is recorded_cleanup
        )
    assert clean(store, recorded) == CleanedCopyOut(done)
    assert not locator.parent.exists()
    assert prepared.identities(retained(path, staged)) == initial
    assert stages.inventory(dest) == before
    completion.assert_owner(path, recorded, staged, completed=True)


def test_cleanup_requires_durable_done_before_moving_locator(source, monkeypatch):
    store, path, _, dest, _, recorded, staged, _, _ = source
    completion.commit(store, recorded)
    completion.complete(store, recorded)

    def fail_to_sync():
        raise StoreError("UncertainCommit", "database sync failed")

    with monkeypatch.context() as patch:
        patch.setattr(store._metadata, "_seal_database", fail_to_sync)
        with pytest.raises(StoreError, match="UncertainCommit"):
            clean(store, recorded)
    assert stages.locator(dest).read_bytes() == staged.claim.encode()
    assert not retained(path, staged).exists()
    assert isinstance(clean(store, recorded), CleanedCopyOut)
