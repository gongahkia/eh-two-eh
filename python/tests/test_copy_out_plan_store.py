"""Exercise copy-out planning, exact SQL ownership and interrupted replay."""

import importlib
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
import test_restore_plan_store as plans
from yeokcham import codec, content, copy_out_plan_store
from yeokcham.attachment_control import AttachmentToken
from yeokcham.copy_out_plan_store import CopyOutPlanReader, CopyOutPlanStore
from yeokcham.errors import Code, ContentError
from yeokcham.identities import SnapshotId, TreeId
from yeokcham.object_files import StoreError
from yeokcham.restore_partial_recovery_store import RestorePartialRecoveryReader

REPO, SPACE = plans.REPO, plans.SPACE
KEY = b"original copy-out"
probe = plans.probe


@pytest.fixture
def source(tmp_path):
    path, live, provision, output = (
        tmp_path / name for name in ("store", "live", "provision", "exports")
    )
    for directory in (live, provision):
        directory.mkdir(mode=0o700)
    output.mkdir(mode=0o755)
    with CopyOutPlanStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        attached = store.attach(
            SPACE,
            parent=live,
            staging=provision,
            leaf=b"work",
            key=b"attach",
            token=AttachmentToken(b"t" * 16),
        )
        earlier = plans.save(store, b"earlier bytes", b"earlier")
        plans.save(store, b"current bytes", b"current")
        yield store, path, live / "work", provision, output, attached, earlier


def write_plan(store, save, destination, key=KEY):
    return store.plan_copy_out(
        save.capture, target_state=save.snapshot, destination=destination, key=key
    )


def test_pins_the_exact_earlier_save_without_touching_live_or_destination(source):
    store, path, work, _, output, attached, earlier = source
    raw = os.fsencode(output) + b"/export-\xff"
    os.mkfifo(work / "unobserved")
    work_inode = (work / "unobserved").lstat().st_ino
    expected = store.workspace(SPACE)

    receipt = write_plan(store, earlier, raw)
    assert receipt.key == KEY
    plan = receipt.plan
    assert plan.target == earlier.capture and plan.target_state == earlier.snapshot
    assert plan.destination == raw and plan.leaf == b"export-\xff"
    assert plan.source_attachment == (attached.claim, attached.seal)
    assert plan.target != expected.cursor and store.workspace(SPACE) == expected
    assert (work / "unobserved").lstat().st_ino == work_inode
    assert list(output.iterdir()) == [] and not (path / "staging").exists()

    with CopyOutPlanReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_plan(SPACE, KEY) == receipt
        assert reader.inspect_copy_out_plan(SPACE, b"absent key") is None
    with closing(plans.connect(path)) as db:
        assert db.execute(
            "SELECT plan,space,root FROM copy_out_plan_pin"
        ).fetchall() == [
            (receipt.identity.raw, SPACE.raw, earlier.snapshot.raw),
        ]
        assert db.execute("SELECT id,key,wire FROM copy_out_plan").fetchall() == [
            (receipt.identity.raw, KEY, plan.encode()),
        ]
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == []
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_historical_retry_ignores_later_destination_and_source_changes(
    source, monkeypatch
):
    store, path, work, _, output, _, earlier = source
    dest = output / "export"
    original = write_plan(store, earlier, dest)
    with pytest.raises(StoreError, match="already has an original key"):
        write_plan(store, earlier, dest, b"second key for same Plan")
    repeated = plans.save(store, b"earlier bytes", b"new occurrence of earlier State")
    assert repeated.snapshot == earlier.snapshot and repeated.capture != earlier.capture
    with pytest.raises(StoreError, match="RequestMismatch"):
        write_plan(store, repeated, dest)
    with pytest.raises(StoreError, match="RequestMismatch"):
        write_plan(store, earlier, output / "other")
    dest.mkdir()
    (dest / "foreign").write_bytes(b"existing data")
    moved = output.with_name("moved")
    output.rename(moved)
    output.mkdir()
    dest.mkdir()
    (dest / "foreign").write_bytes(b"replacement data")
    work.rename(work.with_name("relocated source"))

    def no_native_access(*args):
        pytest.fail("replaying a recorded Plan surveyed the destination")

    monkeypatch.setattr(copy_out_plan_store, "_survey_destination", no_native_access)
    assert write_plan(store, earlier, os.fsencode(dest)) == original
    with CopyOutPlanReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_plan(SPACE, KEY) == original
    assert (dest / "foreign").read_bytes() == b"replacement data"
    assert (moved / "export" / "foreign").read_bytes() == b"existing data"


@pytest.mark.parametrize("occupant", ("empty", "folder", "file", "dangling-link"))
def test_occupied_destination_refuses_without_a_plan(source, occupant):
    store, path, _, _, output, _, earlier = source
    dest = output / "export"
    if occupant in ("empty", "folder"):
        dest.mkdir()
        if occupant == "folder":
            (dest / "original").write_bytes(b"precious")
    elif occupant == "file":
        dest.write_bytes(b"precious")
    else:
        dest.symlink_to("missing")
    before = dest.lstat()
    with pytest.raises(StoreError, match="DestinationExists") as blocked:
        write_plan(store, earlier, dest)
    assert blocked.value.code == "DestinationExists"
    after = dest.lstat()
    assert (after.st_ino, after.st_mtime_ns, after.st_mode) == (
        before.st_ino,
        before.st_mtime_ns,
        before.st_mode,
    )
    if occupant == "empty":
        assert list(dest.iterdir()) == []
    elif occupant == "file":
        assert dest.read_bytes() == b"precious"
    elif occupant == "folder":
        assert (dest / "original").read_bytes() == b"precious"
    else:
        assert os.readlink(dest) == "missing" and not (output / "missing").exists()
    with CopyOutPlanReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_plan(SPACE, KEY) is None


def test_direct_parent_must_exist_and_have_a_qualified_binding(source):
    store, path, work, provision, output, _, earlier = source
    alias = output.with_name("ancestor link")
    alias.symlink_to(output, target_is_directory=True)
    for dest in (
        output / "missing" / "export",
        alias / "export",
        path / "objects" / "export",
    ):
        with pytest.raises(StoreError, match="RecoveryRequired"):
            write_plan(store, earlier, dest)
    assert not (output / "missing").exists() and list(output.iterdir()) == []

    # Even without a marker, the recorded native source and provisioning path are protected.
    marker = work / ".yeokcham-v2"
    marker.rename(output / "held marker")
    for parent in (work, provision):
        with pytest.raises(StoreError, match="overlaps recorded attachment storage"):
            write_plan(store, earlier, parent / "export")
        assert not (parent / "export").exists()
    with CopyOutPlanReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_plan(SPACE, KEY) is None


@pytest.mark.parametrize("change", ("parent", "arrival"))
def test_preflight_rechecks_parent_and_absence_after_verifying_target(
    source, monkeypatch, change
):
    store, path, _, _, output, _, earlier = source
    moved = output.with_name("moved")
    dest = output / "export"
    verify = copy_out_plan_store.load_copy_out_state

    def change_destination(*args, **kwargs):
        result = verify(*args, **kwargs)
        if change == "parent":
            output.rename(moved)
            output.mkdir()
        else:
            dest.mkdir()
        return result

    monkeypatch.setattr(copy_out_plan_store, "load_copy_out_state", change_destination)
    refusal = "parent binding changed" if change == "parent" else "DestinationExists"
    with pytest.raises(StoreError, match=refusal):
        write_plan(store, earlier, dest)
    if change == "parent":
        assert list(output.iterdir()) == list(moved.iterdir()) == []
    else:
        assert dest.is_dir() and list(dest.iterdir()) == []
    with CopyOutPlanReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_plan(SPACE, KEY) is None


def test_target_must_match_the_exact_save_and_have_a_complete_closure(source):
    store, path, _, _, output, _, earlier = source
    dest = output / "export"
    with pytest.raises(ContentError, match="Save does not name the exact State"):
        store.plan_copy_out(
            earlier.capture,
            target_state=SnapshotId(b"x" * 32),
            destination=dest,
            key=KEY,
        )
    body = content.write_content([b"earlier bytes"], lambda identity, raw: None)
    member = path / "objects" / body.hex()
    member.rename(output / "held content")
    with pytest.raises(ContentError) as unavailable:
        write_plan(store, earlier, dest)
    assert unavailable.value.code is Code.UNAVAILABLE
    (output / "held content").rename(member)

    objects = {}
    file = content.write_content([b"reserved ordinary bytes"], objects.__setitem__)
    tree = content.encode_tree(
        [content.File(b".yeokcham-v2", content.Mode.REGULAR, file)]
    )
    tree_id = codec.object_id(tree)
    raw = content.encode_snapshot(TreeId(tree_id.raw))
    oid = codec.object_id(raw)
    objects.update({tree_id: tree, oid: raw})
    blocked = store.append_capture(
        SPACE,
        SnapshotId(oid.raw),
        objects.get,
        expected=store.workspace(SPACE),
        key=b"reserved",
    )
    with pytest.raises(ContentError, match="unsupported target"):
        write_plan(store, blocked, dest)
    assert not dest.exists()
    with CopyOutPlanReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_plan(SPACE, KEY) is None


def test_plan_from_unattached_space_replays_after_attachment(tmp_path):
    path, output, provisioning = (
        tmp_path / name for name in ("store", "exports", "provision")
    )
    for name in (output, provisioning):
        name.mkdir(mode=0o700)
    with CopyOutPlanStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        earlier = plans.save(store, b"source Save without an attachment", b"save")
        original = write_plan(store, earlier, output / "export")
        assert original.plan.source_attachment is None
        store.attach(
            SPACE,
            parent=output,
            staging=provisioning,
            leaf=b"current",
            key=b"attach",
            token=AttachmentToken(b"t" * 16),
        )
        assert write_plan(store, earlier, output / "export") == original


def test_sql_checks_exact_save_ownership_and_immutability(source):
    store, path, _, _, output, _, earlier = source
    receipt = write_plan(store, earlier, output / "export")
    with pytest.raises(StoreError, match="InvalidStore"):
        RestorePartialRecoveryReader.open(path, REPO)
    with closing(plans.connect(path)) as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable copy-out Plan"):
            db.execute("UPDATE copy_out_plan SET key=?", (b"replacement",))
        with pytest.raises(sqlite3.IntegrityError, match="retained copy-out Plan"):
            db.execute("DELETE FROM copy_out_plan")
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute(
                """INSERT INTO copy_out_plan SELECT ?,space,?,target_seq,?,parent,leaf,
                   store_root,source_claim,source_seal,wire FROM copy_out_plan""",
                (b"p" * 32, b"forged", b"x" * 32),
            )
        with pytest.raises(
            sqlite3.IntegrityError, match="exact source Space attachment"
        ):
            db.execute(
                """INSERT INTO copy_out_plan SELECT ?,space,?,target_seq,target_state,
                   parent,leaf,store_root,NULL,NULL,wire FROM copy_out_plan""",
                (b"p" * 32, b"forged"),
            )
        assert db.execute("SELECT id FROM copy_out_plan").fetchall() == [
            (receipt.identity.raw,)
        ]


def command(path, save, dest, mode):
    code = """
import os
import sys
from pathlib import Path
from yeokcham.identities import CaptureId, RepositoryId, SnapshotId, WorkspaceId
from yeokcham.copy_out_plan_store import CopyOutPlanStore

with CopyOutPlanStore.open(Path(sys.argv[1]), RepositoryId(b'r'*32), timeout=5) as store:
    if sys.argv[5] == 'lose':
        def stop(event):
            if event == 'copy-out-plan-committed':
                os._exit(73)
        store._metadata._event = stop
    plan = store.plan_copy_out(
        CaptureId(WorkspaceId(b'w'*16), int(sys.argv[2])),
        target_state=SnapshotId.from_hex(sys.argv[3]), destination=Path(sys.argv[4]),
        key=b'original copy-out')
    print(plan.identity.hex())
"""
    return [
        sys.executable,
        "-B",
        "-c",
        code,
        str(path),
        str(save.capture.sequence),
        save.snapshot.hex(),
        str(dest),
        mode,
    ]


def test_sqlite_rollback_and_lost_reply_retry_with_the_original_key(
    source, tmp_path, probe
):
    store, path, _, _, output, _, earlier = source
    dest = output / "export"
    shim = tmp_path / "copy-out.so"
    importlib.import_module("persistent_attachment_boundaries").compile_faults(shim)
    worker = command(path, earlier, dest, "normal")
    killed = subprocess.run(
        worker,
        capture_output=True,
        check=False,
        timeout=30,
        env={
            **os.environ,
            "LD_PRELOAD": str(shim),
            "M1B1_FAULT_FILE": str(path / "metadata.sqlite3-journal"),
            "M1B1_FAULT_MODE": "kill-sync",
        },
    )
    assert (
        killed.returncode == -signal.SIGKILL
        and b"SIGKILL at SQLite sync" in killed.stderr
    )
    with pytest.raises(StoreError, match="RecoveryRequired"):
        CopyOutPlanReader.open(path, REPO)
    with CopyOutPlanStore.open(path, REPO) as reopened:
        assert reopened.workspace(SPACE) == store.workspace(SPACE)
        with closing(plans.connect(path)) as db:
            assert db.execute("SELECT id FROM copy_out_plan").fetchall() == []
    lost = subprocess.run(
        command(path, earlier, dest, "lose"),
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert lost.returncode == 73 and not lost.stdout, lost.stderr
    with (
        subprocess.Popen(
            worker, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as first,
        subprocess.Popen(
            worker, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as second,
    ):
        outputs = [process.communicate(timeout=20) for process in (first, second)]
        assert first.returncode == second.returncode == 0, outputs
    result = write_plan(store, earlier, dest)
    assert all(out.decode().strip() == result.identity.hex() for out, _ in outputs)
    with closing(plans.connect(path)) as db:
        assert db.execute("SELECT id,key FROM copy_out_plan").fetchall() == [
            (result.identity.raw, KEY)
        ]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert not dest.exists() and not (path / "staging").exists()
