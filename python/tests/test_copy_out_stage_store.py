"""Verify private copy-out staging through actual filesystem and SQLite oracles."""

import errno
import importlib
import os
import signal
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing, contextmanager

import pytest
import test_copy_out_plan_store as plans
import test_restore_plan_store as restore_fixtures
import test_restore_prepared_store as saves
from yeokcham.attachment_control import AttachmentToken
from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.copy_out_plan_store import CopyOutPlanReader
from yeokcham.copy_out_stage_control import CopyOutClaim
from yeokcham.copy_out_stage_store import CopyOutStageReader, CopyOutStageStore
from yeokcham.errors import ContentError
from yeokcham.object_files import StoreError

REPO, SPACE, KEY = plans.REPO, plans.SPACE, plans.KEY
probe = plans.probe


@contextmanager
def planned(root, kind="small", *, store_type=CopyOutStageStore, repository=REPO):
    path, parent, provision, output, target = (
        root / name for name in ("store", "live", "provision", "exports", "target")
    )
    for directory in (parent, provision, output, target):
        directory.mkdir(mode=0o700)
    if kind != "empty":
        (target / "f").write_bytes(b"Save bytes")
        (target / "second").write_bytes(b"second file")
    if kind == "rich":
        (target / "empty").mkdir()
        binary = target / os.fsdecode(b"raw-\xff")
        binary.write_bytes(b"\r\n\0" + bytes(range(256)) * 1024)
        binary.chmod(0o755)
        os.symlink(b"raw-\xff\n", os.fsencode(target / "link"))
        (target / "nested").mkdir()
        (target / "nested" / ".git").write_bytes(b"included nested name")
    with store_type.initialize(path, repository, timeout=5) as store:
        store.register_workspace(SPACE)
        store.attach(
            SPACE,
            parent=parent,
            staging=provision,
            leaf=b"work",
            key=b"attach",
            token=AttachmentToken(b"t" * 16),
        )
        chosen = saves.save_directory(store, target, b"chosen Save")
        restore_fixtures.save(store, b"later Save", b"later")
        live = parent / "work"
        (live / "f").write_bytes(b"later live work")
        destination = output / "export"
        receipt = plans.write_plan(store, chosen, destination)
        yield store, path, live, destination, target, receipt


@pytest.fixture
def source(tmp_path):
    with planned(tmp_path) as data:
        yield data


def stage(store, receipt, key=KEY):
    return store.stage_copy_out(SPACE, key=key, plan=receipt.identity)


def path_for(path, token):
    return path / "staging" / "copy-out" / token.hex()


def locator(candidate):
    return candidate / ".yeokcham-v2" / "claim.cbor"


def inventory(root):
    output = {}
    for directory, folders, files in os.walk(os.fsencode(root), followlinks=False):
        if directory == os.fsencode(root) and b".yeokcham-v2" in folders:
            folders.remove(b".yeokcham-v2")
        for member in folders + files:
            path = os.path.join(directory, member)
            info = os.lstat(path)
            entry = os.path.relpath(path, os.fsencode(root))
            if stat.S_ISLNK(info.st_mode):
                output[entry] = ("link", os.readlink(path))
            elif stat.S_ISDIR(info.st_mode):
                output[entry] = ("directory",)
            else:
                with open(path, "rb") as payload:
                    output[entry] = ("file", bool(info.st_mode & 0o111), payload.read())
    return output


@pytest.mark.parametrize("kind", ("rich", "empty"))
def test_stages_the_exact_save_and_syncs_its_private_locator(tmp_path, kind):
    with planned(tmp_path, kind) as (store, path, live, dest, target, receipt):
        expected = store.workspace(SPACE)
        staged = stage(store, receipt)
        candidate = path_for(path, staged.claim.token)
        assert staged.recorded == receipt
        assert staged.claim.plan == receipt.identity
        assert staged.claim.target == receipt.plan.target_state
        assert inventory(candidate) == inventory(target)
        assert set(candidate.iterdir()) == {
            candidate / entry.name for entry in target.iterdir()
        } | {candidate / ".yeokcham-v2"}
        marker = locator(candidate)
        assert marker.read_bytes() == staged.claim.encode()
        assert CopyOutClaim.decode(marker.read_bytes()) == staged.claim
        assert stat.S_IMODE(marker.stat().st_mode) == 0o400
        assert stat.S_IMODE(candidate.stat().st_mode) == 0o700
        assert not dest.exists() and (live / "f").read_bytes() == b"later live work"
        assert store.workspace(SPACE) == expected
        with closing(restore_fixtures.connect(path)) as db:
            assert db.execute(
                "SELECT plan,operation FROM copy_out_stage_request"
            ).fetchall() == [
                (receipt.identity.raw, staged.claim.operation.raw),
            ]
            assert db.execute(
                "SELECT plan,token,binding,marker,evidence FROM copy_out_staged"
            ).fetchall() == [
                (
                    receipt.identity.raw,
                    staged.claim.token.raw,
                    staged.binding.encode(),
                    staged.claim.encode(),
                    staged.evidence,
                ),
            ]
            assert db.execute("SELECT root FROM copy_out_plan_pin").fetchall() == [
                (receipt.plan.target_state.raw,),
            ]
            assert (
                db.execute("SELECT operation FROM restore_active_owner").fetchall()
                == []
            )
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []

        dest.mkdir()
        (dest / "foreign").write_bytes(b"destination appeared after staging")
        inode = candidate.stat().st_ino
        with CopyOutStageStore.open(path, REPO) as reopened:
            assert stage(reopened, receipt) == staged
        assert list(candidate.parent.iterdir()) == [candidate]
        assert candidate.stat().st_ino == inode
        assert (dest / "foreign").read_bytes() == b"destination appeared after staging"
        with CopyOutStageReader.open(path, REPO) as reader:
            assert reader.inspect_copy_out_stage(SPACE, KEY) == staged
            assert reader.inspect_copy_out_plan(SPACE, KEY) == receipt


@pytest.mark.parametrize("change", ("occupied", "relocated"))
def test_refuses_wrong_key_plan_and_changed_destination_before_a_build(source, change):
    store, path, _, dest, _, receipt = source
    with pytest.raises(ContentError, match="original key"):
        stage(store, receipt, b"wrong key")
    with pytest.raises(StoreError, match="RequestMismatch"):
        store.stage_copy_out(SPACE, key=KEY, plan=CopyOutPlanId(b"x" * 32))
    if change == "occupied":
        dest.mkdir()
        expected = "DestinationExists"
    else:
        dest.parent.rename(dest.parent.with_name("relocated"))
        dest.parent.mkdir()
        expected = "parent or store binding changed"
    with pytest.raises(StoreError, match=expected):
        stage(store, receipt)
    assert not (path / "staging").exists()
    if change == "occupied":
        assert dest.is_dir() and list(dest.iterdir()) == []
    with closing(restore_fixtures.connect(path)) as db:
        assert db.execute("SELECT token FROM copy_out_stage_attempt").fetchall() == []


@pytest.mark.parametrize(
    "change",
    ("bytes", "member-inode", "marker-inode", "locator-child", "git", "parent"),
)
def test_replay_rejects_private_drift_and_preserves_the_record(source, change):
    store, path, _, dest, _, receipt = source
    original = stage(store, receipt)
    candidate = path_for(path, original.claim.token)
    if change == "bytes":
        (candidate / "f").write_bytes(b"changed bytes")
    elif change in ("member-inode", "marker-inode"):
        node = candidate / "f" if change == "member-inode" else locator(candidate)
        held = path.parent / "preserved"
        mode = stat.S_IMODE(node.stat().st_mode)
        node.rename(held)
        node.write_bytes(held.read_bytes())
        node.chmod(mode)
        assert node.stat().st_ino != held.stat().st_ino
    elif change == "locator-child":
        (locator(candidate).parent / "foreign").write_bytes(b"later data")
    elif change == "git":
        (candidate / ".git").mkdir()
    else:
        parent = candidate.parent
        parent.rename(parent.with_name("relocated"))
        parent.mkdir(mode=0o700)
        (parent.with_name("relocated") / candidate.name).rename(candidate)
    with pytest.raises((StoreError, ContentError)):
        stage(store, receipt)
    with CopyOutStageReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_stage(SPACE, KEY) == original
    assert candidate.is_dir() and not dest.exists()
    with closing(restore_fixtures.connect(path)) as db:
        assert db.execute("SELECT token FROM copy_out_stage_attempt").fetchall() == [
            (original.claim.token.raw,)
        ]


def test_sync_failure_keeps_private_attempt_and_retries_under_same_operation(
    source, monkeypatch
):
    store, path, _, dest, _, receipt = source
    real_fsync = os.fsync

    def bad_sync(fd):
        if os.readlink(f"/proc/self/fd/{fd}").endswith("/.yeokcham-v2/claim.cbor"):
            raise OSError(errno.EIO, "injected copy-out locator sync failure")
        real_fsync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", bad_sync)
        with pytest.raises(StoreError, match="injected copy-out locator sync failure"):
            stage(store, receipt)
    with closing(restore_fixtures.connect(path)) as db:
        operation, token = db.execute(
            "SELECT operation,token FROM copy_out_stage_request JOIN copy_out_stage_attempt USING(plan)"
        ).fetchone()
        assert db.execute("SELECT token FROM copy_out_staged").fetchall() == []
    abandoned = path_for(path, token)
    marker = locator(abandoned).read_bytes()
    resumed = stage(store, receipt)
    assert resumed.claim.operation.raw == operation and resumed.claim.token.raw != token
    assert inventory(abandoned) == inventory(path_for(path, resumed.claim.token))
    assert locator(abandoned).read_bytes() == marker
    assert not dest.exists()


def test_a_change_after_sync_prevents_a_sealed_stage(source):
    store, path, _, dest, _, receipt = source
    candidate = None

    def edit_after_sync(event):
        nonlocal candidate
        if event == "copy-out-stage-attempt-committed":
            with closing(restore_fixtures.connect(path)) as db:
                (token,) = db.execute(
                    "SELECT token FROM copy_out_stage_attempt"
                ).fetchone()
            candidate = path_for(path, token)
        elif event == "copy-out-stage-synced":
            assert candidate is not None
            (candidate / "f").write_bytes(b"changed after sync")

    store._metadata.fault = edit_after_sync
    try:
        with pytest.raises(ContentError, match="differs from the exact Save"):
            stage(store, receipt)
    finally:
        store._metadata.fault = None
    assert (
        candidate is not None
        and (candidate / "f").read_bytes() == b"changed after sync"
    )
    with CopyOutStageReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_stage(SPACE, KEY) is None
    assert not dest.exists()


def test_a_destination_arriving_during_staging_keeps_its_bytes(source):
    store, path, _, dest, target, receipt = source

    def occupy(event):
        if event == "copy-out-stage-built":
            dest.mkdir()
            (dest / "foreign").write_bytes(b"later work at the destination")

    store._metadata.fault = occupy
    try:
        staged = stage(store, receipt)
    finally:
        store._metadata.fault = None
    assert inventory(path_for(path, staged.claim.token)) == inventory(target)
    assert inventory(dest) == {
        b"foreign": ("file", False, b"later work at the destination")
    }
    assert stage(store, receipt) == staged


def test_existing_attempt_slot_is_preserved_without_adopting_it(source):
    store, path, _, dest, _, receipt = source
    planted = []

    def occupy(event):
        if event == "copy-out-stage-attempt-committed":
            with closing(restore_fixtures.connect(path)) as db:
                (token,) = db.execute(
                    "SELECT token FROM copy_out_stage_attempt"
                ).fetchone()
            path_for_token = path_for(path, token)
            for directory in (
                path_for_token.parent.parent,
                path_for_token.parent,
                path_for_token,
            ):
                directory.mkdir(mode=0o700)
            (path_for_token / "foreign").write_bytes(b"preserve")
            planted.append(path_for_token)

    store._metadata.fault = occupy
    try:
        with pytest.raises(StoreError, match="File exists"):
            stage(store, receipt)
    finally:
        store._metadata.fault = None
    (foreign,) = planted
    assert (foreign / "foreign").read_bytes() == b"preserve" and not locator(
        foreign
    ).exists()
    assert inventory(path_for(path, stage(store, receipt).claim.token)) != inventory(
        foreign
    )
    assert not dest.exists()


_WORKER = """
import os
import signal
import sys
from pathlib import Path

from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.copy_out_stage_store import CopyOutStageStore
from yeokcham.identities import RepositoryId, WorkspaceId

path = Path(sys.argv[1])
with CopyOutStageStore.open(path, RepositoryId(b'r' * 32), timeout=5) as store:
    def stop(event):
        if event == sys.argv[3]:
            os.kill(os.getpid(), signal.SIGKILL)
        if sys.argv[3] == 'journal-sync' and event == 'copy-out-stage-before-commit':
            os.environ['M1B1_FAULT_FILE'] = str(path / 'metadata.sqlite3-journal')
            os.environ['M1B1_FAULT_MODE'] = 'kill-sync'
    store._metadata.fault = stop
    receipt = store.stage_copy_out(WorkspaceId(b'w' * 16), key=b'original copy-out',
                                   plan=CopyOutPlanId.from_hex(sys.argv[2]))
    print(receipt.claim.token.hex())
"""


@pytest.mark.parametrize(
    "cut",
    (
        "copy-out-stage-entry-written",
        "copy-out-stage-synced",
        "journal-sync",
        "copy-out-stage-committed",
    ),
)
def test_process_interruption_retries_exact_plan_and_preserves_attempts(
    source, tmp_path, probe, cut
):
    store, path, _, dest, target, receipt = source
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "stage-fault.so"
        importlib.import_module("persistent_attachment_boundaries").compile_faults(shim)
        env["LD_PRELOAD"] = str(shim)
    command = [sys.executable, "-B", "-c", _WORKER, str(path), receipt.identity.hex()]
    killed = subprocess.run(
        [*command, cut], capture_output=True, timeout=30, check=False, env=env
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr
    if cut == "journal-sync":
        assert b"SIGKILL at SQLite sync" in killed.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            CopyOutStageReader.open(path, REPO)
    with (
        CopyOutStageStore.open(path, REPO),
        closing(restore_fixtures.connect(path)) as db,
    ):
        operation, token = db.execute(
            "SELECT operation,token FROM copy_out_stage_request JOIN copy_out_stage_attempt USING(plan)"
        ).fetchone()
        sealed = cut == "copy-out-stage-committed"
        assert db.execute("SELECT token FROM copy_out_staged").fetchall() == (
            [(token,)] if sealed else []
        )
    previous = path_for(path, token)
    before = inventory(previous)
    assert bool(before) and not dest.exists()
    with (
        subprocess.Popen(
            [*command, "none"], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as first,
        subprocess.Popen(
            [*command, "none"], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as second,
    ):
        outputs = [child.communicate(timeout=20) for child in (first, second)]
        assert first.returncode == second.returncode == 0, outputs
    resumed = stage(store, receipt)
    assert resumed.claim.operation.raw == operation
    assert (resumed.claim.token.raw == token) is sealed
    assert all(out.decode().strip() == resumed.claim.token.hex() for out, _ in outputs)
    assert inventory(previous) == before
    assert inventory(path_for(path, resumed.claim.token)) == inventory(target)
    assert not dest.exists()


def test_sql_binds_attempts_to_plans_and_preserves_the_single_seal(source):
    store, path, _, _, _, receipt = source
    staged = stage(store, receipt)
    with pytest.raises(StoreError, match="InvalidStore"):
        CopyOutPlanReader.open(path, REPO)
    with closing(restore_fixtures.connect(path)) as db:
        for table in (
            "copy_out_stage_request",
            "copy_out_stage_attempt",
            "copy_out_staged",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="retained copy-out stage"):
                db.execute(f"DELETE FROM {table}")
        with pytest.raises(sqlite3.IntegrityError, match="immutable copy-out stage"):
            db.execute("UPDATE copy_out_staged SET evidence=?", (b"x" * 32,))
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute(
                "INSERT INTO copy_out_stage_attempt VALUES(?,?)", (b"x" * 16, b"y" * 32)
            )
        with pytest.raises(sqlite3.IntegrityError, match="already has a sealed stage"):
            db.execute(
                "INSERT INTO copy_out_stage_attempt VALUES(?,?)",
                (b"x" * 16, receipt.identity.raw),
            )
        assert db.execute("SELECT token FROM copy_out_staged").fetchall() == [
            (staged.claim.token.raw,)
        ]
