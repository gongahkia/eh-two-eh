"""Verify ordered Safety moves, retained prefixes and original-serial retry."""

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
import test_restore_safety_action_store as first
import test_restore_safety_store as safety
from yeokcham import codec
from yeokcham.object_files import StoreError
from yeokcham.restore_operation_progress import OperationAction
from yeokcham.restore_safety_moves_store import (
    RestoreSafetyMovesReader,
    RestoreSafetyMovesStore,
)

REPO, SPACE, KEY = first.REPO, first.SPACE, first.KEY
probe = prepared.probe


def prepare_multiple(work, earlier):
    (work / "f").write_bytes(b"unexpected edit to a known file")
    (work / "remove").rename(earlier / "keep earlier original directory")


@pytest.fixture
def ready(tmp_path):
    yield from first.make_ready(
        tmp_path,
        writer=RestoreSafetyMovesStore,
        edit=prepare_multiple,
    )


def apply(store, serial=6, *, key=KEY):
    return store.apply_next(SPACE, key=key, expected_serial=serial)


def test_all_moves_verify_and_retain_the_exact_earlier_pairs(ready):
    store, path, work, earlier, ready = ready
    state = store.workspace(SPACE)
    with RestoreSafetyMovesReader.open(path, REPO) as reader:
        history = reader.history(SPACE)
    numbered = earlier.with_name("1")
    actions = [codec.decode(wire) for wire in ready.plan.intent.actions]
    assert [(action[5], action[11]) for action in actions] == [
        ([b"convert"], 1),
        ([b"f"], 1),
        ([b"remove"], 0),
        ([b"unexpected"], 2),
    ]
    live_paths = [work / os.fsdecode(action[5][0]) for action in actions]
    slots = [numbered / str(ordinal) for ordinal in range(len(actions))]
    identity = lambda node: node.lstat().st_ino if node.exists() else None
    live_ids = [identity(node) for node in live_paths]
    stage_ids = [identity(node) for node in slots]
    original_link = earlier / "0" / "original-link"
    before_link = original_link.lstat().st_ino
    receipts = []
    for ordinal in range(len(actions)):
        result = apply(store, 6 + ordinal)
        assert result.operation.progress.action is OperationAction.RECOVERY_SAFETY_ACK
        assert result.operation.progress.serial == 7 + ordinal
        assert result.pair is not None and result.pair.ordinal == ordinal
        wire = codec.decode(result.pair.wire)
        assert wire[3:6] == [1, 7 + ordinal, ordinal]
        assert wire[11] == 3
        assert [identity(node) for node in live_paths] == stage_ids[
            : ordinal + 1
        ] + live_ids[ordinal + 1 :]
        assert [identity(node) for node in slots] == live_ids[
            : ordinal + 1
        ] + stage_ids[ordinal + 1 :]
        receipts.append(result)

    assert receipts[-1].pair.state == ready.plan.intent.result
    assert (numbered / "0").read_bytes() == b"directory becomes file"
    assert (numbered / "1").read_bytes() == b"unexpected edit to a known file"
    assert (numbered / "3").read_bytes() == b"keep me"
    assert original_link.lstat().st_ino == before_link
    assert (
        earlier / "keep earlier original directory" / "only-copy"
    ).read_bytes() == b"precious"
    assert apply(store, 10).operation == receipts[-1].operation
    assert apply(store, 10).pair is None
    with pytest.raises(StoreError):
        apply(store, 7, key=b"another key")
    with pytest.raises(StoreError, match="Stale"):
        store.apply_first_safety_action(SPACE, key=KEY, expected_serial=7)
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"pending Materialized", b"ordinary")
    with pytest.raises(StoreError, match="owns its displaced files"):
        store.pause_recovery(SPACE, key=KEY, expected_serial=10)
    assert store.workspace(SPACE) == state
    (work / "later").write_bytes(b"work after acknowledgments")
    for serial, previous in enumerate(receipts, start=6):
        assert apply(store, serial) == previous
    with RestoreSafetyMovesReader.open(path, REPO) as reader:
        assert reader.history(SPACE) == history
        for ordinal, previous in enumerate(receipts):
            assert reader.inspect_safety_pair(SPACE, KEY, 1, ordinal) == previous.pair
        assert reader.inspect_safety_pair(SPACE, KEY, 1, 4) is None
    with closing(prepared.plans.connect(path)) as db:
        rows = db.execute(
            "SELECT ordinal,stage_observation FROM restore_safety_pair ORDER BY ordinal"
        ).fetchall()
        assert [row[0] for row in rows] == [0, 1, 2, 3]
        pins = set(db.execute("SELECT role,root FROM restore_operation_root"))
        assert all(("safety-stage-evidence", row[1]) in pins for row in rows)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_successive_nested_moves_use_updated_parent_inventory(tmp_path, probe):
    for store, path, work, original, _, _, _ in prepared.make_operation(
        tmp_path, RestoreSafetyMovesStore
    ):
        prepared.prepare(store, prepared.stage(store))
        parent = work / "remove"
        first_file, second_file = parent / "nested A", parent / "nested B"
        first_file.write_bytes(b"A")
        second_file.write_bytes(b"B")
        parent_inode = parent.stat().st_ino
        store.cancel_restore(SPACE, key=KEY, expected_serial=1)
        plan = safety.prepare(store, 2)
        recovery.begin(store, plan.draft)
        store.publish_safety_stage(SPACE, key=KEY, expected_serial=3)
        first_receipt = apply(store, 4)
        last_receipt = apply(store, 5)
        assert first_receipt.pair is not None and first_receipt.pair.ordinal == 0
        assert (
            last_receipt.pair is not None
            and last_receipt.pair.state == plan.intent.safety
        )
        assert not first_file.exists() and not second_file.exists()
        numbered = prepared.generation(path, original).with_name("1")
        assert (numbered / "0").read_bytes() == b"A"
        assert (numbered / "1").read_bytes() == b"B"
        assert parent.stat().st_ino == parent_inode


@pytest.mark.parametrize(
    "what",
    (
        "foreign retained",
        "edited retained",
        "retained mode",
        "earlier live",
        "next slot",
    ),
)
def test_changed_earlier_pair_or_next_slot_pauses_before_moving(ready, what):
    store, path, work, earlier, ready = ready
    first_receipt = apply(store)
    retained = earlier.with_name("1") / "0"
    live_file = work / "f"
    next_slot = earlier.with_name("1") / "1"
    before = (live_file.lstat().st_ino, next_slot.lstat().st_ino)
    if what == "foreign retained":
        held = retained.with_name("precise original moved aside")
        retained.rename(held)
        retained.write_bytes(held.read_bytes())
        assert retained.stat().st_ino != held.stat().st_ino
    elif what == "edited retained":
        retained.write_bytes(b"later edits to displaced original")
    elif what == "retained mode":
        retained.chmod(0o640)
    elif what == "earlier live":
        (work / "convert" / "original-link").unlink()
        (work / "convert" / "original-link").symlink_to("../f")
    else:
        next_slot.write_bytes(b"foreign stage bytes")
    paused = apply(store, 7)
    assert paused.pair is None
    assert paused.operation.progress.projection() == (
        8,
        "recovery-safety-pause",
        "paused",
        "pair-unverified",
    )
    assert (live_file.lstat().st_ino, next_slot.lstat().st_ino) == before
    assert live_file.read_bytes() == b"unexpected edit to a known file"
    assert apply(store, 7) == paused and apply(store) == first_receipt
    with pytest.raises(StoreError, match="exact pair"):
        store.resume_safety_action(SPACE, key=KEY, expected_serial=8)
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"still owned", b"ordinary")
    with RestoreSafetyMovesReader.open(path, REPO) as reader:
        assert reader.inspect_safety_ready(SPACE, KEY, 5) == ready
        assert reader.inspect_safety_pair(SPACE, KEY, 1, 1) is None


def test_sql_refuses_a_gap_and_requires_the_acknowledgment_event(ready):
    store, path, _, _, ready = ready
    apply(store)
    op = ready.operation.identity.raw
    row = "INSERT INTO restore_safety_pair VALUES(?,1,?,8,?,?,?,?,?,?)"
    params = (b"d" * 32, b"s" * 32, b"o" * 32, b"a pair", b"g" * 32, b"e" * 32)
    with closing(prepared.plans.connect(path)) as db:
        for ordinal in (0, 2, 4):
            with pytest.raises(
                sqlite3.IntegrityError, match="exact action and predecessor"
            ):
                db.execute(row, (op, ordinal, *params))
        db.execute("BEGIN IMMEDIATE")
        db.execute(row, (op, 1, *params))
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
    assert apply(store, 7).pair.ordinal == 1


def test_earlier_slot_changed_during_preflight_stops_before_next_rename(
    ready, monkeypatch
):
    store, _, work, earlier, _ = ready
    apply(store)
    stage = earlier.with_name("1")
    live_file, next_slot = work / "f", stage / "1"
    identities = (live_file.stat().st_ino, next_slot.stat().st_ino)

    def edit_before_move(event):
        if event == "restore-action-before-rename":
            (stage / "0").write_bytes(b"new data in earlier retained slot")

    with monkeypatch.context() as patch:
        patch.setattr(store._metadata, "_event", edit_before_move)
        paused = apply(store, 7)
    assert paused.pair is None
    assert paused.operation.progress.action is OperationAction.RECOVERY_SAFETY_PAUSE
    assert identities == (live_file.stat().st_ino, next_slot.stat().st_ino)
    assert (stage / "0").read_bytes() == b"new data in earlier retained slot"


_WORKER = (
    first._WORKER.replace("RestoreSafetyActionStore", "RestoreSafetyMovesStore")
    .replace("restore_safety_action_store", "restore_safety_moves_store")
    .replace("expected_serial=6", "expected_serial=7")
)


@pytest.mark.parametrize(
    "cut",
    (
        "restore-action-before-rename",
        "restore-action-renamed",
        "restore-action-stage-synced",
        "restore-safety-action-before-commit",
        "journal-sync",
        "restore-safety-action-committed",
    ),
)
def test_interrupt_later_action_and_acknowledge_exact_post_pair_once(
    ready, tmp_path, probe, cut
):
    store, path, work, earlier, publication = ready
    first_result = apply(store)
    stage = earlier.with_name("1")
    live_file, retained = work / "f", stage / "1"
    ids = (live_file.stat().st_ino, retained.stat().st_ino)
    first_ids = ((work / "convert").stat().st_ino, (stage / "0").stat().st_ino)
    expected = store.workspace(SPACE)
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "later-move.so"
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
            RestoreSafetyMovesReader.open(path, REPO)
    assert (live_file.stat().st_ino, retained.stat().st_ino) == (
        ids if cut == "restore-action-before-rename" else ids[::-1]
    )
    with RestoreSafetyMovesStore.open(path, REPO) as reopened:
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute(
                "SELECT count(*) FROM restore_safety_attempt"
            ).fetchone() == (1,)
            assert db.execute(
                "SELECT count(*) FROM restore_safety_pair"
            ).fetchone() == (1 + int(cut == "restore-safety-action-committed"),)
        resumed = apply(reopened, 7)
        assert resumed.pair is not None and resumed.pair.ordinal == 1
        assert resumed.operation.identity == publication.operation.identity
        assert apply(reopened, 7) == resumed
        assert apply(reopened) == first_result
        assert reopened.workspace(SPACE) == expected
        assert apply(reopened, 8).pair.ordinal == 2
    assert (live_file.stat().st_ino, retained.stat().st_ino) == ids[::-1]
    assert ((work / "convert").stat().st_ino, (stage / "0").stat().st_ino) == first_ids
    assert retained.read_bytes() == b"unexpected edit to a known file"
    with RestoreSafetyMovesReader.open(path, REPO) as reader:
        assert reader.inspect_safety_pair(SPACE, KEY, 1, 1) == resumed.pair


def test_later_sync_failure_resumes_same_generation_and_next_ordinal(
    ready, monkeypatch
):
    store, _, work, earlier, _ = ready
    first_result = apply(store)
    stage = earlier.with_name("1")
    first_ids = ((work / "convert").stat().st_ino, (stage / "0").stat().st_ino)
    second_ids = ((work / "f").stat().st_ino, (stage / "1").stat().st_ino)
    sync = os.fsync
    events = []

    def fail_after_rename(fd):
        if events and events[-1] == "restore-action-renamed":
            events.append("failed")
            raise OSError(errno.EIO, "fixture fsync failure")
        sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(store._metadata, "_event", events.append)
        patch.setattr(os, "fsync", fail_after_rename)
        paused = apply(store, 7)
    assert paused.pair is None
    assert paused.operation.progress.projection() == (
        8,
        "recovery-safety-pause",
        "paused",
        "durability-unverified",
    )
    assert ((work / "f").stat().st_ino, (stage / "1").stat().st_ino) == second_ids[::-1]
    resumed = store.resume_safety_action(SPACE, key=KEY, expected_serial=8)
    second = apply(store, 9)
    third = apply(store, 10)
    assert second.pair is not None and second.pair.ordinal == 1
    assert third.pair is not None and third.pair.ordinal == 2
    assert apply(store) == first_result and apply(store, 7) == paused
    assert apply(store, 9) == second
    assert store.resume_safety_action(SPACE, key=KEY, expected_serial=8) == resumed
    assert ((work / "f").stat().st_ino, (stage / "1").stat().st_ino) == second_ids[::-1]
    assert ((work / "convert").stat().st_ino, (stage / "0").stat().st_ino) == first_ids
