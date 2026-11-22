"""Qualify exact replanning after one or more Safety attempts displaced files."""

import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace

import pytest
import test_restore_prepared_store as prepared
import test_restore_recovery_store as recovery
import test_restore_safety_action_store as first
import test_restore_safety_moves_store as moves
import test_restore_safety_switched_store as switched
from yeokcham.object_files import StoreError
from yeokcham.restore_operation_progress import OperationAction
from yeokcham.restore_partial_recovery_store import (
    RestorePartialRecoveryReader,
    RestorePartialRecoveryStore,
)

REPO, SPACE, KEY = first.REPO, first.SPACE, first.KEY
probe = prepared.probe


@pytest.fixture
def ready(tmp_path):
    yield from first.make_ready(
        tmp_path, writer=RestorePartialRecoveryStore, edit=moves.prepare_multiple
    )


def pause(store, serial):
    return store.pause_recovery(SPACE, key=KEY, expected_serial=serial).progress.serial


def plan_safety(store, serial):
    return store.prepare_restore_safety(SPACE, key=KEY, expected_serial=serial)


def publish(store, draft):
    admitted = recovery.begin(store, draft)
    return store.publish_safety_stage(
        SPACE, key=KEY, expected_serial=admitted.operation.progress.serial
    )


def finish(store, serial):
    materialized = store.materialize_restore(SPACE, key=KEY, expected_serial=serial)
    assert materialized.proof is not None
    result = store.commit_restore(
        SPACE, key=KEY, expected_serial=materialized.operation.progress.serial
    )
    assert result.receipt is not None
    done_serial = result.operation.progress.serial
    done = store.complete_restore(SPACE, key=KEY, expected_serial=done_serial)
    assert done.receipt is not None
    assert store.complete_restore(SPACE, key=KEY, expected_serial=done_serial) == done
    return done


@pytest.mark.parametrize("mode", ("keep", "safety"))
def test_replan_multiple_attempts_preserves_slots_through_done(ready, mode):
    store, path, work, earlier, initial = ready
    first_pair = moves.apply(store, 6)
    slot1 = earlier.with_name("1") / "0"
    work_f = work / "f"
    f_inode = work_f.stat().st_ino
    original_nodes = [slot1, earlier / "0" / "original-link"]
    original_ids = [node.lstat().st_ino for node in original_nodes]
    pause1 = pause(store, first_pair.operation.progress.serial)
    next_plan = plan_safety(store, pause1)
    assert next_plan.intent.generation == 2
    assert next_plan.intent.operation == initial.operation.identity
    assert [stage.generation for stage in next_plan.draft.retained_stages] == [1]
    confirmed_serial = publish(store, next_plan.draft).operation.progress.serial
    second_pair = moves.apply(store, confirmed_serial)
    assert second_pair.pair is not None and second_pair.pair.ordinal == 0
    slot2 = earlier.with_name("2") / "0"
    assert slot2.stat().st_ino == f_inode
    assert slot2.read_bytes() == b"unexpected edit to a known file"
    pause2 = pause(store, second_pair.operation.progress.serial)

    if mode == "keep":
        draft = recovery.prepare(store, pause2)
        admitted = recovery.begin(store, draft)
        done = finish(store, admitted.operation.progress.serial)
        assert (work / "unexpected").read_bytes() == b"keep me"
        assert not (work / "remove").exists()
    else:
        plan = plan_safety(store, pause2)
        draft = plan.draft
        ready3 = publish(store, draft)
        proof = switched.finish_moves(store, ready3)
        result = switched.switch(store, proof.operation.progress.serial)
        assert result.receipt is not None
        done = store.complete_restore(
            SPACE, key=KEY, expected_serial=result.operation.progress.serial
        )
        assert done.receipt is not None
        assert (work / "remove" / "only-copy").read_bytes() == b"precious"
        assert not (work / "unexpected").exists()
        assert (earlier.with_name("3") / "1").read_bytes() == b"keep me"

    assert [stage.generation for stage in draft.retained_stages] == [1, 2]
    assert [node.lstat().st_ino for node in original_nodes] == original_ids
    assert os.readlink(original_nodes[1]) == "../f"
    assert slot1.read_bytes() == b"directory becomes file"
    assert slot2.stat().st_ino == f_inode
    assert moves.apply(store, 6) == first_pair
    assert moves.apply(store, confirmed_serial) == second_pair
    assert recovery.begin(store, next_plan.draft).draft == next_plan.draft
    prepared.plans.save(store, b"after Done", b"next ordinary Save")
    with RestorePartialRecoveryReader.open(path, REPO) as reader:
        assert reader.inspect_completed(SPACE, KEY) == done
        assert reader.inspect_safety_pair(SPACE, KEY, 1, 0) == first_pair.pair
        assert reader.inspect_safety_pair(SPACE, KEY, 2, 0) == second_pair.pair
        assert (
            reader.read_recovery_tree(
                SPACE, KEY, pause2, retained_generation=2, max_file_bytes=100
            )[b"0",].data
            == b"unexpected edit to a known file"
        )
    with closing(prepared.plans.connect(path)) as db:
        pins = set(db.execute("SELECT role,root FROM restore_completed_pin"))
        for stage in draft.retained_stages:
            assert ("recovery-stage", stage.state.raw) in pins
            assert ("recovery-stage-evidence", stage.evidence.raw) in pins
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == []
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_confirmation_and_refresh_bind_numbered_stage_bytes_and_identity(ready):
    store, path, work, earlier, publication = ready
    moves.apply(store)
    slot = earlier.with_name("1") / "0"
    inode = slot.stat().st_ino
    sibling = slot.with_name("foreign placement")
    slot.rename(sibling)
    slot.write_bytes(sibling.read_bytes())
    serial = pause(store, 7)
    with pytest.raises(StoreError, match="unlocated original"):
        recovery.prepare(store, serial)
    slot.unlink()
    sibling.rename(slot)

    draft = recovery.prepare(store, serial)
    for key, expected, confirmation in (
        (KEY, serial, replace(recovery.confirm(draft), nonce=b"x" * 16)),
        (KEY, serial - 1, recovery.confirm(draft)),
        (b"another key", serial, recovery.confirm(draft)),
    ):
        with pytest.raises(StoreError):
            store.begin_recovery(
                SPACE, key=key, expected_serial=expected, confirmation=confirmation
            )
    slot.write_bytes(b"later edit to the retained inode")
    with pytest.raises(StoreError, match="superseded Safety stage differs"):
        recovery.begin(store, draft)
    assert slot.stat().st_ino == inode
    assert (work / "f").read_bytes() == b"unexpected edit to a known file"

    refreshed_serial = pause(store, serial)
    refreshed = recovery.prepare(store, refreshed_serial)
    assert refreshed.intent.generation == draft.intent.generation == 2
    assert refreshed.retained_stages[0].state != draft.retained_stages[0].state
    assert refreshed.intent.identity != draft.intent.identity
    with pytest.raises(StoreError, match="Stale"):
        recovery.begin(store, draft)
    with RestorePartialRecoveryReader.open(path, REPO) as reader:
        assert reader.inspect_recovery_generation(SPACE, KEY, 2) is None
        assert (
            reader.inspect_operation(SPACE, KEY).identity
            == publication.operation.identity
        )
    assert recovery.begin(store, refreshed).draft == refreshed


_WORKER = moves._WORKER.replace(
    "RestoreSafetyMovesStore", "RestorePartialRecoveryStore"
).replace("restore_safety_moves_store", "restore_partial_recovery_store")


@pytest.mark.parametrize(
    "cut", ("restore-action-before-rename", "restore-action-renamed")
)
def test_process_death_before_ack_can_replan_without_repeating_move(ready, cut):
    store, path, work, earlier, initial = ready
    first_pair = moves.apply(store)
    stage = earlier.with_name("1")
    f = work / "f"
    inode = f.stat().st_ino
    staged_bytes = (stage / "1").read_bytes()
    caught = subprocess.run(
        [sys.executable, "-B", "-c", _WORKER, str(path), cut],
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert caught.returncode == -signal.SIGKILL, caught.stderr
    moved = cut == "restore-action-renamed"
    original = stage / "1" if moved else f
    assert original.stat().st_ino == inode
    with RestorePartialRecoveryStore.open(path, REPO) as reopened:
        serial = pause(reopened, 7)
        if not moved:
            holding = path.parent / "held original"
            f.rename(holding)
            with pytest.raises(StoreError, match="interrupted Safety move"):
                recovery.prepare(reopened, serial)
            holding.rename(f)
        draft = recovery.prepare(reopened, serial)
        assert draft.intent.operation == initial.operation.identity
        assert recovery.begin(reopened, draft).draft == draft
        assert original.stat().st_ino == inode
        assert original.read_bytes() == b"unexpected edit to a known file"
        assert moves.apply(reopened, 6) == first_pair
        with pytest.raises(StoreError, match="different transition"):
            moves.apply(reopened, 7)
    with RestorePartialRecoveryReader.open(path, REPO) as reader:
        assert reader.inspect_safety_pair(SPACE, KEY, 1, 1) is None
        assert reader.read_recovery_tree(
            SPACE, KEY, serial, retained_generation=1, max_file_bytes=100
        )[b"1",].data == (b"unexpected edit to a known file" if moved else staged_bytes)


def test_sql_confirmation_requires_each_numbered_stage(ready):
    store, path, _, _, _ = ready
    moves.apply(store)
    serial = pause(store, 7)
    draft = recovery.prepare(store, serial)
    confirmation = recovery.confirm(draft)
    operation = draft.intent.operation.raw
    with closing(prepared.plans.connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(
            sqlite3.IntegrityError, match="retained Recovery numbered stage"
        ):
            db.execute(
                "DELETE FROM restore_recovery_numbered WHERE operation=?", (operation,)
            )
        # Remove the witness only inside this disposable transaction.
        db.execute("DROP TRIGGER restore_recovery_numbered_no_delete")
        db.execute(
            "DELETE FROM restore_recovery_numbered WHERE operation=?", (operation,)
        )
        with pytest.raises(sqlite3.IntegrityError, match="exact current intent"):
            db.execute(
                "INSERT INTO restore_recovery_generation VALUES(?,?,?,?,?,?,?)",
                (
                    operation,
                    2,
                    serial + 1,
                    serial,
                    confirmation.intent.raw,
                    confirmation.nonce,
                    confirmation.encode(REPO, SPACE),
                ),
            )
        db.execute("ROLLBACK")
    assert (
        recovery.begin(store, draft).operation.progress.action
        is OperationAction.RECOVER
    )


_CONFIRM_WORKER = (
    recovery._WORKER.replace("RestoreRecoveryStore", "RestorePartialRecoveryStore")
    .replace("RestoreRecoveryReader", "RestorePartialRecoveryReader")
    .replace("restore_recovery_store", "restore_partial_recovery_store")
    .replace("space, key, 4", "space, key, 8")
    .replace("expected_serial=4", "expected_serial=8")
)


@pytest.mark.parametrize("cut", ("before-commit", "committed"))
def test_replan_confirmation_is_atomic_across_process_death(ready, cut):
    store, path, _, earlier, _ = ready
    moves.apply(store)
    serial = pause(store, 7)
    draft = recovery.prepare(store, serial)
    slot = earlier.with_name("1") / "0"
    inode = slot.stat().st_ino
    child = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            _CONFIRM_WORKER,
            str(path),
            f"restore-recovery-{cut}",
        ],
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute(
            "SELECT max(generation) FROM restore_recovery_generation"
        ).fetchone() == (2 if cut == "committed" else 1,)
        assert db.execute(
            "SELECT count(*) FROM restore_recovery_numbered"
        ).fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM restore_active_owner").fetchone() == (
            1,
        )
    with RestorePartialRecoveryStore.open(path, REPO) as reopened:
        assert recovery.prepare(reopened, serial) == draft
        result = recovery.begin(reopened, draft)
        assert result.operation.progress.serial == serial + 1
        assert recovery.begin(reopened, draft) == result
        assert slot.stat().st_ino == inode


def test_superseded_stage_drift_blocks_next_move_and_done(ready, monkeypatch):
    store, path, work, earlier, _ = ready
    moves.apply(store)
    plan = plan_safety(store, pause(store, 7))
    published = publish(store, plan.draft)
    serial = published.operation.progress.serial
    original = earlier.with_name("1") / "0"
    old_bytes = original.read_bytes()
    live_inode = (work / "f").stat().st_ino

    def drift(event):
        if event == "restore-action-before-rename":
            original.write_bytes(b"new bytes in the abandoned stage")

    with monkeypatch.context() as patch:
        patch.setattr(store._metadata, "_event", drift)
        blocked = moves.apply(store, serial)
    assert blocked.operation.progress.action is OperationAction.RECOVERY_SAFETY_PAUSE
    assert blocked.pair is None and (work / "f").stat().st_ino == live_inode

    # The pause can be replanned with the edited bytes still in the original inode.
    pause_serial = blocked.operation.progress.serial
    draft = recovery.prepare(store, pause_serial)
    assert [stage.generation for stage in draft.retained_stages] == [1, 2]
    confirmed = recovery.begin(store, draft)
    proof = store.materialize_restore(
        SPACE, key=KEY, expected_serial=confirmed.operation.progress.serial
    )
    result = store.commit_restore(
        SPACE, key=KEY, expected_serial=proof.operation.progress.serial
    )
    assert result.receipt is not None
    original.write_bytes(old_bytes)
    stalled = store.complete_restore(
        SPACE, key=KEY, expected_serial=result.operation.progress.serial
    )
    assert stalled.receipt is None
    assert stalled.operation.progress.action is OperationAction.RECOVERY_COMPLETE_PAUSE
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"still locked", b"ordinary Save")
    with pytest.raises(StoreError, match="before Materialized"):
        recovery.prepare(store, stalled.operation.progress.serial)
    original.write_bytes(b"new bytes in the abandoned stage")
    resumed = store.resume_completion(
        SPACE, key=KEY, expected_serial=stalled.operation.progress.serial
    )
    done = store.complete_restore(
        SPACE, key=KEY, expected_serial=resumed.progress.serial
    )
    assert done.receipt is not None
    with RestorePartialRecoveryReader.open(path, REPO) as reader:
        assert reader.inspect_completed(SPACE, KEY) == done
