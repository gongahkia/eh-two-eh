"""Verify the first live Safety move, displaced originals, and crash retry."""

import errno
import importlib
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
import test_restore_prepared_store as prepared
import test_restore_recovery_store as recovery
import test_restore_safety_store as safety
from yeokcham import codec
from yeokcham.object_files import StoreError
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_operation_progress import OperationAction, OperationPhase
from yeokcham.restore_safety_action_store import (
    RestoreSafetyActionReader,
    RestoreSafetyActionStore,
)

REPO, SPACE, KEY = prepared.REPO, prepared.SPACE, prepared.KEY
probe = prepared.probe


def make_ready(
    tmp_path, *, kind="exchange", writer=RestoreSafetyActionStore, edit=None
):
    for store, path, work, original, _, _, _ in prepared.make_operation(
        tmp_path, writer
    ):
        staged = prepared.stage(store)
        prepared.prepare(store, staged)
        store.begin_applying(
            SPACE,
            key=KEY,
            expected_serial=1,
            confirmation=RestoreConfirmation(
                original.identity, staged.identity, staged.nonce
            ),
        )
        store.apply_next(SPACE, key=KEY, expected_serial=2)
        store.cancel_restore(SPACE, key=KEY, expected_serial=3)
        earlier = prepared.generation(path, original)
        (work / "unexpected").write_bytes(b"keep me")
        if kind == "install":
            (work / "convert").rename(earlier / "displaced target copy")
        elif kind == "retain":
            (work / "a-new").mkdir()
            (work / "a-new" / "my-data").write_bytes(b"new user data")
        if edit is not None:
            edit(work, earlier)
        plan = safety.prepare(store)
        recovery.begin(store, plan.draft)
        ready = store.publish_safety_stage(SPACE, key=KEY, expected_serial=5)
        yield store, path, work, earlier, ready


@pytest.fixture
def ready(tmp_path):
    yield from make_ready(tmp_path)


def apply(store, serial=6):
    return store.apply_next(SPACE, key=KEY, expected_serial=serial)


@pytest.mark.parametrize("kind", ("install", "exchange", "retain"))
def test_first_move_keeps_exact_native_originals_and_pins_its_pair(
    tmp_path, probe, kind
):
    for store, path, work, earlier, ready in make_ready(tmp_path, kind=kind):
        slot = earlier.with_name("1") / "0"
        action = codec.decode(ready.plan.intent.actions[0])
        assert action[11] == {"install": 0, "exchange": 1, "retain": 2}[kind]
        live = work / os.fsdecode(action[5][0])
        pre = live.lstat().st_ino if live.exists() else None
        post = slot.lstat().st_ino if slot.exists() else None
        old_link = earlier / "0" / "original-link"
        old_inode = old_link.lstat().st_ino
        unexpected = work / "unexpected"
        unexpected_inode = unexpected.stat().st_ino
        initial = store.workspace(SPACE)
        with pytest.raises(StoreError):
            store.apply_first_safety_action(SPACE, key=b"foreign", expected_serial=6)
        with pytest.raises(StoreError, match="Stale"):
            store.apply_first_safety_action(SPACE, key=KEY, expected_serial=5)
        result = apply(store)
        assert result.operation.progress.projection() == (
            7,
            "recovery-safety-ack",
            "recovery",
            None,
        )
        assert result.pair is not None
        pair = result.pair
        wire = codec.decode(pair.wire)
        assert wire[2:6] == [ready.operation.identity.raw, 1, 7, 0]
        assert wire[7:] == [
            1,
            [0] if post is None else [1, action[8]],
            [0],
            [0] if pre is None else [1, action[7]],
            3,
            None,
        ]
        assert (live.lstat().st_ino if live.exists() else None) == post
        assert (slot.lstat().st_ino if slot.exists() else None) == pre
        if pre is not None:
            retained = (
                slot.read_bytes()
                if kind == "exchange"
                else (slot / "my-data").read_bytes()
            )
            assert retained == (
                b"directory becomes file" if kind == "exchange" else b"new user data"
            )
        assert old_link.lstat().st_ino == old_inode and os.readlink(old_link) == "../f"
        assert unexpected.stat().st_ino == unexpected_inode
        assert unexpected.read_bytes() == b"keep me"
        with RestoreSafetyActionReader.open(path, REPO) as reader:
            assert reader.inspect_safety_pair(SPACE, KEY, 1) == pair
            assert reader.inspect_safety_pair(SPACE, KEY, 2) is None
            assert reader.inspect_operation(SPACE, KEY) == result.operation
            assert reader.inspect_safety_ready(SPACE, KEY, 5) == ready
        with closing(prepared.plans.connect(path)) as db:
            roots = set(
                db.execute(
                    "SELECT role,root FROM restore_operation_root WHERE operation=?",
                    (ready.operation.identity.raw,),
                )
            )
            assert ("pair-state", pair.state.raw) in roots
            assert db.execute(
                "SELECT operation FROM restore_active_owner"
            ).fetchall() == [(ready.operation.identity.raw,)]
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert store.workspace(SPACE) == initial
        with pytest.raises(StoreError, match="Busy"):
            prepared.plans.save(store, b"later", b"locked")
        with pytest.raises(StoreError, match="RecoveryRequired"):
            apply(store, 7)
        with pytest.raises(StoreError, match="owns its displaced files"):
            store.pause_recovery(SPACE, key=KEY, expected_serial=7)
        unexpected.write_bytes(b"later changes do not change the receipt")
        assert apply(store) == result


@pytest.mark.parametrize("where", ("live", "numbered", "other staged slot", "retained"))
def test_preflight_refuses_changes_before_enabling_moves(ready, where):
    store, path, work, earlier, ready = ready
    stage = earlier.with_name("1")
    live_inode = (work / "convert").stat().st_ino
    if where == "live":
        (work / "unexpected").write_bytes(b"changed live file")
    elif where == "numbered":
        (stage / "0").rename(earlier.parent / "saved stage slot")
        (stage / "0").mkdir(mode=0o700)
        (stage / "0" / "original-link").symlink_to("../f")
    elif where == "other staged slot":
        (stage / "foreign").write_bytes(b"stage is occupied")
    else:
        (earlier / "0" / "new original").write_bytes(b"new retained bytes")
    with pytest.raises(StoreError):
        apply(store)
    assert (work / "convert").stat().st_ino == live_inode
    assert (work / "convert").read_bytes() == b"directory becomes file"
    with RestoreSafetyActionReader.open(path, REPO) as reader:
        assert reader.inspect_operation(SPACE, KEY) == ready.operation
        assert reader.inspect_safety_pair(SPACE, KEY, 1) is None
    with closing(prepared.plans.connect(path)) as db:
        assert not db.execute("SELECT * FROM restore_safety_attempt").fetchall()
    pause = store.pause_recovery(SPACE, key=KEY, expected_serial=6)
    assert pause.progress.action is OperationAction.RECOVERY_PAUSE
    assert pause.progress.phase is OperationPhase.PAUSED


@pytest.mark.parametrize("changed", (True, False))
def test_first_action_from_unstarted_original_restore_can_be_nested_or_empty(
    tmp_path, probe, changed
):
    for store, _, work, original, _, _, _ in prepared.make_operation(
        tmp_path, RestoreSafetyActionStore
    ):
        prepared.prepare(store, prepared.stage(store))
        new = work / "remove" / "nested work"
        new.write_bytes(b"new nested data")
        store.cancel_restore(SPACE, key=KEY, expected_serial=1)
        if not changed:
            new.unlink()
        plan = safety.prepare(store, 2)
        recovery.begin(store, plan.draft)
        ready = store.publish_safety_stage(SPACE, key=KEY, expected_serial=3)
        result = apply(store, 4)
        if changed:
            assert result.pair is not None and result.operation.progress.serial == 5
            assert codec.decode(plan.intent.actions[0])[5] == [
                b"remove",
                b"nested work",
            ]
            slot = (
                prepared.generation(store._metadata.path, original).with_name("1") / "0"
            )
            assert not new.exists() and slot.read_bytes() == b"new nested data"
            assert apply(store, 4) == result
        else:
            assert result.pair is None and result.operation == ready.operation
            assert not plan.intent.actions and apply(store, 4) == result


def test_fsync_failure_pauses_same_generation_then_replays_without_another_move(
    ready, monkeypatch
):
    store, path, work, earlier, ready = ready
    live = work / "convert"
    slot = earlier.with_name("1") / "0"
    before = live.stat().st_ino
    after = slot.stat().st_ino
    assert before != after
    syncing = os.fsync
    events = []

    def signal_rename(name):
        events.append(name)

    def fail_after_rename(fd):
        if events and events[-1] == "restore-action-renamed":
            events.append("failed")
            raise OSError(errno.EIO, "fixture fsync failure")
        syncing(fd)

    with monkeypatch.context() as patch:
        patch.setattr(store._metadata, "_event", signal_rename)
        patch.setattr(os, "fsync", fail_after_rename)
        paused = apply(store)
    assert paused.pair is None
    assert paused.operation.progress.projection() == (
        7,
        "recovery-safety-pause",
        "paused",
        "durability-unverified",
    )
    assert live.stat().st_ino == after and slot.stat().st_ino == before
    assert apply(store) == paused
    with pytest.raises(StoreError):
        store.pause_recovery(SPACE, key=KEY, expected_serial=7)
    with pytest.raises(StoreError):
        safety.prepare(store, 7)
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"still locked", b"no")
    resumed = store.resume_safety_action(SPACE, key=KEY, expected_serial=7)
    assert resumed.progress.action is OperationAction.RECOVERY_SAFETY_RESUME
    with monkeypatch.context() as patch:

        def no_rename(name):
            if name == "restore-action-before-rename":
                pytest.fail("a post-pair attempted another rename")

        patch.setattr(store._metadata, "_event", no_rename)
        result = apply(store, 8)
    assert result.operation.progress.serial == 9
    assert result.pair is not None
    assert result.operation.identity == ready.operation.identity
    assert live.stat().st_ino == after and slot.stat().st_ino == before
    assert store.resume_safety_action(SPACE, key=KEY, expected_serial=7) == resumed
    with RestoreSafetyActionReader.open(path, REPO) as reader:
        assert reader.inspect_safety_pair(SPACE, KEY, 1) == result.pair


def test_same_bytes_foreign_original_in_slot_pauses_until_exact_inode_is_back(
    ready, monkeypatch
):
    store, path, work, earlier, _ = ready
    slot = earlier.with_name("1") / "0"
    kept = earlier.parent / "original moved aside"
    foreign = earlier.parent / "foreign moved aside"
    original_inode = (work / "convert").stat().st_ino

    def substitute_after_move(event):
        if event == "restore-action-stage-synced":
            slot.rename(kept)
            slot.write_bytes(kept.read_bytes())

    with monkeypatch.context() as patch:
        patch.setattr(store._metadata, "_event", substitute_after_move)
        paused = apply(store)
    assert paused.pair is None
    assert paused.operation.progress.projection() == (
        7,
        "recovery-safety-pause",
        "paused",
        "pair-unverified",
    )
    assert kept.stat().st_ino == original_inode
    assert (
        slot.stat().st_ino != original_inode and slot.read_bytes() == kept.read_bytes()
    )
    with pytest.raises(StoreError, match="exact pair"):
        store.resume_safety_action(SPACE, key=KEY, expected_serial=7)
    with RestoreSafetyActionReader.open(path, REPO) as reader:
        assert reader.inspect_safety_pair(SPACE, KEY, 1) is None
    slot.rename(foreign)
    kept.rename(slot)
    store.resume_safety_action(SPACE, key=KEY, expected_serial=7)
    assert apply(store, 8).pair is not None
    assert slot.stat().st_ino == original_inode
    assert foreign.read_bytes() == slot.read_bytes()


_WORKER = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_safety_action_store import RestoreSafetyActionStore

path, cut = Path(sys.argv[1]), sys.argv[2]
with RestoreSafetyActionStore.open(path, RepositoryId(b'r'*32)) as store:
    def die(event):
        if cut == 'journal-sync' and event == 'restore-safety-action-before-commit':
            os.environ['M1B1_FAULT_FILE'] = str(path / 'metadata.sqlite3-journal')
        if event == cut:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    store.apply_next(WorkspaceId(b'w'*16), key=b'original restore', expected_serial=6)
"""


@pytest.mark.parametrize(
    "cut",
    (
        "restore-safety-attempt-committed",
        "restore-action-renamed",
        "restore-action-live-synced",
        "restore-safety-action-before-commit",
        "journal-sync",
        "restore-safety-action-committed",
    ),
)
def test_interrupted_first_move_replays_original_serial(ready, tmp_path, probe, cut):
    store, path, work, earlier, ready = ready
    live = work / "convert"
    slot = earlier.with_name("1") / "0"
    before, after = live.stat().st_ino, slot.stat().st_ino
    expected = store.workspace(SPACE)
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "safety-action.so"
        importlib.import_module("persistent_attachment_boundaries").compile_faults(shim)
        env.update(LD_PRELOAD=str(shim), M1B1_FAULT_MODE="kill-sync")
    worker = subprocess.run(
        [sys.executable, "-B", "-c", _WORKER, str(path), cut],
        env=env,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert worker.returncode == -signal.SIGKILL, worker.stderr
    if cut == "journal-sync":
        assert b"SIGKILL at SQLite sync" in worker.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            RestoreSafetyActionReader.open(path, REPO)
    moved = cut != "restore-safety-attempt-committed"
    assert (live.stat().st_ino, slot.stat().st_ino) == (
        (after, before) if moved else (before, after)
    )
    with RestoreSafetyActionStore.open(path, REPO) as reopened:
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute(
                "SELECT count(*) FROM restore_safety_attempt"
            ).fetchone() == (1,)
            assert db.execute(
                "SELECT count(*) FROM restore_safety_pair"
            ).fetchone() == (int(cut == "restore-safety-action-committed"),)
        if cut != "restore-safety-action-committed":
            with pytest.raises(StoreError, match="owns its displaced files"):
                reopened.pause_recovery(SPACE, key=KEY, expected_serial=6)
        result = apply(reopened)
        assert result.pair is not None and result.pair.serial == 7
        assert apply(reopened) == result
        assert reopened.workspace(SPACE) == expected
    assert (live.stat().st_ino, slot.stat().st_ino) == (after, before)
    assert slot.read_bytes() == b"directory becomes file"
    assert (work / "unexpected").read_bytes() == b"keep me"
    with RestoreSafetyActionReader.open(path, REPO) as reader:
        assert reader.inspect_safety_ready(SPACE, KEY, 5) == ready
        assert reader.inspect_safety_pair(SPACE, KEY, 1) == result.pair


def test_sql_needs_move_authority_and_exact_pair_to_acknowledge(ready):
    store, path, _, _, publication = ready
    op = publication.operation.identity.raw
    event = "INSERT INTO restore_operation_event VALUES(?,7,'recovery-safety-ack','recovery',NULL)"
    with closing(prepared.plans.connect(path)) as db:
        with pytest.raises(sqlite3.IntegrityError, match="exact predecessor"):
            db.execute(event, (op,))
        with pytest.raises(sqlite3.IntegrityError, match="exact action"):
            db.execute(
                "INSERT INTO restore_safety_pair VALUES(?,1,0,7,?,?,?,?)",
                (op, b"d" * 32, b"s" * 32, b"o" * 32, b"pair"),
            )
        with pytest.raises(sqlite3.IntegrityError, match="exact published generation"):
            db.execute(
                "INSERT INTO restore_safety_attempt VALUES(?,1,5,?,?)",
                (
                    op,
                    publication.plan.intent.identity.raw,
                    publication.plan.intent.actions[0],
                ),
            )
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT INTO restore_safety_attempt VALUES(?,1,6,?,?)",
            (
                op,
                publication.plan.intent.identity.raw,
                publication.plan.intent.actions[0],
            ),
        )
        with pytest.raises(sqlite3.IntegrityError, match="exact predecessor"):
            db.execute(
                "INSERT INTO restore_operation_event VALUES(?,7,'recovery-pause','paused','recovery-requested')",
                (op,),
            )
        db.execute("ROLLBACK")
    result = apply(store)
    assert result.pair is not None
    with closing(prepared.plans.connect(path)) as db:
        for table in ("restore_safety_attempt", "restore_safety_pair"):
            with pytest.raises(sqlite3.IntegrityError, match="retained Safety move"):
                db.execute(f"DELETE FROM {table} WHERE operation=?", (op,))
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
