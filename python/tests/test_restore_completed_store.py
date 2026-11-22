"""Qualification of final retention, original-key replay and Space release."""

import errno
import importlib
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
import test_restore_committed_store as committed
import test_restore_materialized_store as materialized
import test_restore_prepared_store as prepared
from yeokcham import codec, restore_materialized_native
from yeokcham.attachment_control import (
    AttachmentClaimId,
    AttachmentSealId,
    AttachmentToken,
)
from yeokcham.attachment_writer import AttachmentReceipt
from yeokcham.object_files import StoreError
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_completed_store import (
    RestoreCompletedReader,
    RestoreCompletedStore,
)
from yeokcham.restore_operation_progress import (
    OperationAction,
    OperationPhase,
    PauseReason,
)

REPO, SPACE, KEY, CHECKPOINT = (
    prepared.REPO,
    prepared.SPACE,
    prepared.KEY,
    prepared.CHECKPOINT,
)
probe = prepared.probe


@pytest.fixture
def operation(tmp_path):
    for store, path, work, original, _, _, _ in prepared.make_operation(
        tmp_path, RestoreCompletedStore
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
        materialized.apply_all(store)
        proof = materialized.materialize(store)
        switched = committed.commit(store)
        yield store, path, work, original, staged, proof, switched


def complete(store, serial=9):
    return store.complete_restore(SPACE, key=KEY, expected_serial=serial)


def test_done_retains_originals_and_releases_the_space_for_save_and_restore(operation):
    store, path, work, original, staged, proof, switched = operation
    state = store.workspace(SPACE)
    slots = prepared.generation(path, original)
    kept = [slots / "2", slots / "0" / "original-link", slots / "4" / "only-copy"]
    inodes = [entry.lstat().st_ino for entry in kept]
    (work / "later").write_bytes(b"later private edit")
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"ordinary", b"next Save")
    with RestoreCompletedReader.open(path, REPO) as reader:
        assert reader.inspect_completed(SPACE, KEY) is None
    with pytest.raises(StoreError, match="Stale"):
        complete(store, 8)

    done = complete(store)
    assert done.operation.progress.phase is OperationPhase.COMPLETED
    assert done.operation.progress.serial == 10
    assert done.receipt.label == "Done"
    assert done.receipt.switched == switched.receipt
    assert done.receipt.generation == staged.stage
    assert done.receipt.retained_state == proof.proof.retained_state
    assert store.workspace(SPACE) == state
    assert (work / "later").read_bytes() == b"later private edit"
    assert [entry.lstat().st_ino for entry in kept] == inodes
    assert [
        kept[0].read_bytes(),
        kept[1].readlink().as_posix(),
        kept[2].read_bytes(),
    ] == [b"unsaved", "../f", b"precious"]
    assert (
        store.retain_state(
            SPACE, key=KEY, capture_key=CHECKPOINT, expected_serial=0
        ).operation
        == original.identity
    )
    with pytest.raises(StoreError, match="retention is closed"):
        store.retain_state(
            SPACE, key=KEY, capture_key=b"after Done", expected_serial=10
        )

    saved = prepared.plans.save(store, b"ordinary", b"next Save")
    with RestoreCompletedReader.open(path, REPO) as reader:
        assert reader.history(SPACE)[-1].parent == switched.receipt.target.identity
        assert reader.inspect_completed(SPACE, KEY) == done
        assert reader.inspect_committed(SPACE, KEY) == switched
        assert reader.inspect_materialized(SPACE, KEY) == proof
        assert reader.inspect_pair(SPACE, KEY, 2) is not None
        assert reader.inspect_recovery(SPACE, KEY).operation == done.operation
        pins = {(role, root) for role, root in _completed_pins(path, original)}
        assert ("retained", done.receipt.retained_state.raw) in pins
        assert ("target", proof.proof.state.raw) in pins
        assert ("working", switched.receipt.safety.snapshot.raw) in pins
        assert {role for role, _ in pins} == {
            "baseline",
            "target",
            "working",
            "retained",
            "pair-state",
            "pair-observation",
            "materialized-observation",
        }

    intent = original.plan.intent
    next_key = b"second restore"
    target = switched.receipt.target
    store.record_plan(
        expected=store.workspace(SPACE),
        attachment=AttachmentReceipt(
            AttachmentClaimId(intent.attachment_claim),
            AttachmentSealId(intent.attachment_seal),
        ),
        target=target.identity,
        target_state=target.snapshot,
        key=next_key,
    )
    second = store.start_operation(SPACE, key=next_key)
    store.retain_state(SPACE, key=next_key, capture_key=CHECKPOINT, expected_serial=0)
    next_stage = store.stage_restore(
        SPACE, key=next_key, capture_key=CHECKPOINT, expected_serial=0
    )
    next_prepared = store.prepare_restore(
        SPACE, key=next_key, plan=next_stage.identity, expected_serial=0
    )
    assert next_prepared.reserved_sequence == saved.capture.sequence + 1
    assert complete(store) == done
    assert committed.commit(store) == switched
    store.begin_applying(
        SPACE,
        key=next_key,
        expected_serial=1,
        confirmation=RestoreConfirmation(
            second.identity, next_stage.identity, next_stage.nonce
        ),
    )
    for serial in range(2, 2 + len(next_stage.actions)):
        store.apply_next(SPACE, key=next_key, expected_serial=serial)
    materialized_serial = 2 + len(next_stage.actions)
    store.materialize_restore(SPACE, key=next_key, expected_serial=materialized_serial)
    second_switch = store.commit_restore(
        SPACE, key=next_key, expected_serial=materialized_serial + 1
    )
    assert (
        store.complete_restore(
            SPACE, key=next_key, expected_serial=second_switch.operation.progress.serial
        ).receipt.label
        == "Done"
    )
    assert [entry.lstat().st_ino for entry in kept] == inodes
    assert complete(store) == done


def _completed_pins(path, operation):
    with closing(prepared.plans.connect(path)) as db:
        return db.execute(
            "SELECT role,root FROM restore_completed_pin WHERE operation=?",
            (operation.identity.raw,),
        ).fetchall()


def test_done_qualifies_the_private_stage_even_after_the_live_root_moves(operation):
    store, _, work, _, _, _, switched = operation
    moved = work.with_name("moved")
    work.rename(moved)
    work.mkdir()
    (work / "new occupant").write_bytes(b"foreign data")
    assert complete(store).receipt.switched == switched.receipt
    assert (work / "new occupant").read_bytes() == b"foreign data"
    assert (moved / "f").read_bytes() == b"target executable"


def test_unverified_original_keeps_the_space_owned_until_original_key_retry(operation):
    store, path, work, original, _, _, switched = operation
    slots = prepared.generation(path, original)
    link = slots / "0" / "original-link"
    displaced_name = work.parent / "original-link"
    link.rename(displaced_name)
    link.symlink_to("../f")
    foreign_inode = link.lstat().st_ino
    paused = complete(store)
    assert paused.receipt is None
    assert paused.operation.progress.action is OperationAction.COMPLETE_PAUSE
    assert paused.operation.progress.reason is PauseReason.RETENTION_UNVERIFIED
    assert complete(store) == paused
    assert committed.commit(store) == switched
    with RestoreCompletedReader.open(path, REPO) as reader:
        assert reader.inspect_completed(SPACE, KEY) is None
        assert (
            reader.inspect_recovery(SPACE, KEY).blocker
            is PauseReason.RETENTION_UNVERIFIED
        )
    assert _completed_pins(path, original) == []
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"ordinary", b"blocked")
    with pytest.raises(StoreError, match="retained original differs"):
        store.resume_completion(SPACE, key=KEY, expected_serial=10)
    assert link.lstat().st_ino == foreign_inode
    assert displaced_name.is_symlink()

    link.rename(work.parent / "foreign-link")
    displaced_name.rename(link)
    resumed = store.resume_completion(SPACE, key=KEY, expected_serial=10)
    assert resumed.progress.phase is OperationPhase.COMMITTED
    done = complete(store, 11)
    assert done.receipt.switched == switched.receipt
    assert store.resume_completion(SPACE, key=KEY, expected_serial=10) == resumed
    assert complete(store) == paused
    assert complete(store, 11) == done
    assert (work.parent / "foreign-link").lstat().st_ino == foreign_inode


def test_zero_action_restore_checks_the_empty_generation_and_releases_without_safety_save(
    tmp_path,
):
    path, live, stage = (tmp_path / name for name in ("store", "live", "provision"))
    live.mkdir(mode=0o700)
    stage.mkdir(mode=0o700)
    with RestoreCompletedStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        attachment = store.attach(
            SPACE,
            parent=live,
            staging=stage,
            leaf=b"report",
            key=b"attach",
            token=AttachmentToken(b"t" * 16),
        )
        target = prepared.plans.save(store, b"exact", b"selected")
        (live / "report" / "f").write_bytes(b"exact")
        store.record_plan(
            expected=store.workspace(SPACE),
            attachment=attachment,
            target=target.capture,
            target_state=target.snapshot,
            key=KEY,
        )
        original = store.start_operation(SPACE, key=KEY)
        store.retain_state(SPACE, key=KEY, capture_key=CHECKPOINT, expected_serial=0)
        staged = prepared.stage(store)
        assert staged.actions == ()
        assert prepared.prepare(store, staged).reserved_sequence is None
        store.begin_applying(
            SPACE,
            key=KEY,
            expected_serial=1,
            confirmation=RestoreConfirmation(
                original.identity, staged.identity, staged.nonce
            ),
        )
        materialized.materialize(store, 2)
        switched = committed.commit(store, 3)
        assert switched.receipt.safety is None
        slots = prepared.generation(path, original)
        foreign = slots / ".git"
        foreign.write_bytes(b"foreign marker is still a retained-space conflict")
        paused = complete(store, 4)
        assert paused.receipt is None
        assert paused.operation.progress.reason is PauseReason.RETENTION_UNVERIFIED
        external = tmp_path / "foreign"
        foreign.rename(external)
        store.resume_completion(SPACE, key=KEY, expected_serial=5)
        assert complete(store, 6).receipt.switched == switched.receipt
        assert set(slots.iterdir()) == set()
        assert (
            external.read_bytes()
            == b"foreign marker is still a retained-space conflict"
        )
    with RestoreCompletedReader.open(path, REPO) as reader:
        assert len(reader.history(SPACE)) == 1


@pytest.mark.parametrize("kind", ["after-sync-change", "sync-error"])
def test_fresh_native_verification_requires_stable_receipts_and_successful_sync(
    operation, monkeypatch, kind
):
    store, path, _, original, _, _, _ = operation
    slot = prepared.generation(path, original) / "2"
    if kind == "after-sync-change":

        def change(event):
            if event == "restore-retention-synced":
                slot.write_bytes(b"external change after sync")

        monkeypatch.setattr(store._metadata, "_event", change)
        reason = PauseReason.RETENTION_UNVERIFIED
    else:

        def fail(_):
            raise restore_materialized_native.ApplySyncError(
                OSError(errno.EIO, "retained fsync failed")
            )

        monkeypatch.setattr(restore_materialized_native, "_fsync", fail)
        reason = PauseReason.DURABILITY_UNVERIFIED
    paused = complete(store)
    assert paused.receipt is None
    assert paused.operation.progress.reason is reason
    assert _completed_pins(path, original) == []
    assert slot.read_bytes() == (
        b"external change after sync" if kind == "after-sync-change" else b"unsaved"
    )
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"ordinary", b"blocked")


def test_sql_pairs_done_release_with_exact_retention_and_terminal_event(operation):
    store, path, _, original, staged, proof, switched = operation
    op = original.identity.raw
    generation = codec.encode(staged.stage.value())
    retained = proof.proof.retained_state.raw
    result = (op, 10, switched.operation.progress.serial, generation, retained)
    insert = "INSERT INTO restore_completed VALUES(?,?,?,?,?)"
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == [
            (op,)
        ]
        for wrong in (
            (op, 10, 8, generation, retained),
            (op, 10, 9, b"other generation", retained),
            (op, 10, 9, generation, b"x" * 32),
            (op, 11, 9, generation, retained),
        ):
            with pytest.raises(sqlite3.IntegrityError, match="Completed needs exact"):
                db.execute(insert, wrong)
        with pytest.raises(
            sqlite3.IntegrityError, match="exact predecessor and authority"
        ):
            db.execute(
                "INSERT INTO restore_operation_event VALUES(?,10,'complete','completed',NULL)",
                (op,),
            )
        db.execute("BEGIN IMMEDIATE")
        db.execute(insert, result)
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == [
            (op,)
        ]
        assert db.execute("SELECT * FROM restore_completed_pin").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
        assert db.execute("SELECT * FROM restore_completed").fetchall() == []
        expected_pins = db.execute(
            "SELECT role,root FROM restore_operation_root WHERE operation=?", (op,)
        ).fetchall()
    assert complete(store).receipt is not None
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == []
        assert db.execute("SELECT operation FROM restore_prepared").fetchall() == [
            (op,)
        ]
        assert set(_completed_pins(path, original)) == set(expected_pins)
        for sql in (
            "DELETE FROM restore_completed",
            "UPDATE restore_completed SET retained=zeroblob(32)",
            "UPDATE space SET next_seq=next_seq+1",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql)


@pytest.mark.parametrize(
    "cut",
    ("restore-complete-before-commit", "journal-sync", "restore-complete-committed"),
)
def test_interruption_recovers_retention_release_and_receipt_together(
    operation, tmp_path, probe, cut
):
    store, path, work, original, _, _, switched = operation
    state = store.workspace(SPACE)
    slot = prepared.generation(path, original) / "2"
    inode = slot.stat().st_ino
    worker = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_completed_store import RestoreCompletedStore
with RestoreCompletedStore.open(Path(sys.argv[1]), RepositoryId(b'r'*32)) as store:
    def die(event):
        if event == sys.argv[2]:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    store.complete_restore(WorkspaceId(b'w'*16), key=b'original restore', expected_serial=9)
"""
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "complete.so"
        importlib.import_module("persistent_attachment_boundaries").compile_faults(shim)
        env.update(
            LD_PRELOAD=str(shim),
            M1B1_FAULT_FILE=str(path / "metadata.sqlite3-journal"),
            M1B1_FAULT_MODE="kill-sync",
        )
    killed = subprocess.run(
        [sys.executable, "-B", "-c", worker, str(path), cut],
        capture_output=True,
        check=False,
        env=env,
        timeout=30,
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr
    if cut == "journal-sync":
        assert b"SIGKILL at SQLite sync" in killed.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            RestoreCompletedReader.open(path, REPO)
    (work / "after-death").write_bytes(b"later working data")
    published = cut == "restore-complete-committed"
    with RestoreCompletedStore.open(path, REPO) as reopened:
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute("SELECT count(*) FROM restore_completed").fetchone() == (
                int(published),
            )
            assert db.execute(
                "SELECT count(*) FROM restore_active_owner"
            ).fetchone() == (int(not published),)
            assert db.execute(
                "SELECT count(*) FROM restore_operation_event WHERE action='complete'"
            ).fetchone() == (int(published),)
        assert bool(_completed_pins(path, original)) is published
        assert reopened.workspace(SPACE) == state
        if not published:
            with pytest.raises(StoreError, match="Busy"):
                prepared.plans.save(reopened, b"ordinary", b"after recovery")
        done = complete(reopened)
        assert done.receipt.switched == switched.receipt
        prepared.plans.save(reopened, b"ordinary", b"after recovery")
        assert complete(reopened) == done
    with RestoreCompletedReader.open(path, REPO) as reader:
        assert reader.inspect_completed(SPACE, KEY) == done
        assert reader.inspect_committed(SPACE, KEY) == switched
    assert slot.stat().st_ino == inode
    assert slot.read_bytes() == b"unsaved"
    assert (work / "after-death").read_bytes() == b"later working data"
