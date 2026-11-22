"""Independent qualification of cancellation, retention, and request replay."""

import importlib
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
import test_restore_materialized_store as materialized
import test_restore_prepared_store as prepared
from yeokcham import codec
from yeokcham.attachment_control import (
    AttachmentClaimId,
    AttachmentSealId,
    AttachmentToken,
)
from yeokcham.attachment_writer import AttachmentReceipt
from yeokcham.object_files import StoreError
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_cancelled_store import (
    RestoreCancelledReader,
    RestoreCancelledStore,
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
    for store, path, work, original, _, checkpoint, _ in prepared.make_operation(
        tmp_path, RestoreCancelledStore
    ):
        staged = prepared.stage(store)
        ready = prepared.prepare(store, staged)
        yield store, path, work, ready, checkpoint


def cancel(store, serial=1, key=KEY):
    return store.cancel_restore(SPACE, key=key, expected_serial=serial)


def begin(store, ready, serial=1, key=KEY):
    return store.begin_applying(
        SPACE,
        key=key,
        expected_serial=serial,
        confirmation=RestoreConfirmation(
            ready.operation.identity, ready.staged.identity, ready.staged.nonce
        ),
    )


def pins(path, ready):
    with closing(prepared.plans.connect(path)) as db:
        return set(
            db.execute(
                "SELECT role,root FROM restore_cancelled_pin WHERE operation=?",
                (ready.operation.identity.raw,),
            )
        )


def test_cancel_keeps_the_tree_and_receipt_and_burns_the_safety_reservation(operation):
    store, path, work, ready, checkpoint = operation
    state = store.workspace(SPACE)
    stage = prepared.generation(path, ready.operation)
    original = work / "f"
    paths = (original, work / "convert" / "original-link", stage / "2")
    inodes = [entry.lstat().st_ino for entry in paths]
    assert state.next_sequence == ready.reserved_sequence + 1
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"ordinary", b"later Save")
    with pytest.raises(StoreError, match="RecoveryRequired"):
        cancel(store, key=b"another key")
    for serial in (0, 2):
        with pytest.raises(StoreError, match="Stale"):
            cancel(store, serial)

    cancelled = cancel(store)
    assert cancelled.operation.progress.phase is OperationPhase.CANCELLED
    assert cancelled.operation.progress.serial == 2
    assert cancelled.receipt.label == "Cancelled"
    assert cancelled.receipt.plan == ready.staged.identity
    assert cancelled.receipt.generation == ready.staged.stage
    assert cancelled.receipt.retired_sequence == ready.reserved_sequence
    assert store.workspace(SPACE) == state
    assert [entry.lstat().st_ino for entry in paths] == inodes
    assert original.read_bytes() == b"unsaved"
    assert (work / "remove" / "only-copy").read_bytes() == b"precious"
    assert (stage / "2").read_bytes() == b"target executable"
    assert pins(path, ready) == {
        ("baseline", checkpoint.baseline.raw),
        ("target", checkpoint.target.raw),
        ("working", checkpoint.working.raw),
    }
    for serial in (1, 2):
        with pytest.raises(StoreError, match="Stale"):
            begin(store, ready, serial)
    with pytest.raises(StoreError, match="retention is closed"):
        store.retain_state(
            SPACE, key=KEY, capture_key=b"after cancel", expected_serial=2
        )
    assert (
        store.retain_state(SPACE, key=KEY, capture_key=CHECKPOINT, expected_serial=0)
        == checkpoint
    )

    saved = prepared.plans.save(store, b"ordinary", b"later Save")
    assert saved.capture.sequence == state.next_sequence
    original.write_bytes(b"new working edit")
    with RestoreCancelledReader.open(path, REPO) as reader:
        assert reader.inspect_cancelled(SPACE, KEY) == cancelled
        assert reader.inspect_recovery(SPACE, KEY).blocker is None
        assert reader.inspect_prepared(SPACE, KEY) == ready
        assert reader.inspect_committed(SPACE, KEY) is None
        assert reader.inspect_completed(SPACE, KEY) is None
        assert {row.identity.sequence for row in reader.history(SPACE)} == {
            0,
            1,
            saved.capture.sequence,
        }
    intent = ready.operation.plan.intent
    next_key = b"another restore"
    store.record_plan(
        expected=store.workspace(SPACE),
        attachment=AttachmentReceipt(
            AttachmentClaimId(intent.attachment_claim),
            AttachmentSealId(intent.attachment_seal),
        ),
        target=intent.target,
        target_state=intent.target_state,
        key=next_key,
    )
    store.start_operation(SPACE, key=next_key)
    store.retain_state(SPACE, key=next_key, capture_key=CHECKPOINT, expected_serial=0)
    next_stage = store.stage_restore(
        SPACE, key=next_key, capture_key=CHECKPOINT, expected_serial=0
    )
    assert (
        store.prepare_restore(
            SPACE, key=next_key, plan=next_stage.identity, expected_serial=0
        ).reserved_sequence
        == saved.capture.sequence + 1
    )
    assert cancel(store) == cancelled
    with pytest.raises(StoreError, match="Stale"):
        cancel(store, 2)
    assert original.read_bytes() == b"new working edit"
    assert [entry.lstat().st_ino for entry in paths] == inodes


@pytest.mark.parametrize("after_resume", ["cancel", "apply"])
def test_foreign_stage_entry_pauses_until_unmoved_preimages_are_requalified(
    operation, after_resume
):
    store, path, work, ready, _ = operation
    stage = prepared.generation(path, ready.operation)
    foreign = stage / ".git"
    foreign.write_bytes(b"preserve foreign data")
    paused = cancel(store)
    assert paused.receipt is None
    assert paused.operation.progress.action is OperationAction.CANCEL_PAUSE
    assert paused.operation.progress.reason is PauseReason.PAIR_UNVERIFIED
    assert cancel(store) == paused
    with RestoreCancelledReader.open(path, REPO) as reader:
        assert reader.inspect_cancelled(SPACE, KEY) is None
        assert (
            reader.inspect_recovery(SPACE, KEY).blocker is PauseReason.PAIR_UNVERIFIED
        )
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"blocked", b"active")
    with pytest.raises(StoreError, match="RecoveryRequired"):
        store.resume_cancellation(SPACE, key=KEY, expected_serial=2)
    with pytest.raises(StoreError, match="Stale"):
        begin(store, ready, 2)
    outside = work.parent / "foreign"
    foreign.rename(outside)
    resumed = store.resume_cancellation(SPACE, key=KEY, expected_serial=2)
    assert resumed.progress.action is OperationAction.CANCEL_RESUME
    assert resumed.progress.phase is OperationPhase.PREPARED
    assert resumed.progress.serial == 3
    if after_resume == "cancel":
        assert cancel(store, 3).receipt.retired_sequence == ready.reserved_sequence
    else:
        applied = begin(store, ready, 3)
        assert applied.progress.phase is OperationPhase.APPLYING
        assert begin(store, ready, 3) == applied
        assert store.apply_next(SPACE, key=KEY, expected_serial=4).pair.ordinal == 0
    assert cancel(store) == paused
    assert store.resume_cancellation(SPACE, key=KEY, expected_serial=2) == resumed
    assert outside.read_bytes() == b"preserve foreign data"


def test_cancel_without_a_safety_reservation_leaves_the_next_number_available(tmp_path):
    path, live, provision = (tmp_path / name for name in ("store", "live", "provision"))
    live.mkdir(mode=0o700)
    provision.mkdir(mode=0o700)
    with RestoreCancelledStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        attachment = store.attach(
            SPACE,
            parent=live,
            staging=provision,
            leaf=b"report",
            key=b"attach",
            token=AttachmentToken(b"t" * 16),
        )
        target = prepared.plans.save(store, b"exact", b"original Save")
        (live / "report" / "f").write_bytes(b"exact")
        state = store.workspace(SPACE)
        store.record_plan(
            expected=state,
            attachment=attachment,
            target=target.capture,
            target_state=target.snapshot,
            key=KEY,
        )
        operation = store.start_operation(SPACE, key=KEY)
        store.retain_state(SPACE, key=KEY, capture_key=CHECKPOINT, expected_serial=0)
        ready = prepared.prepare(store, prepared.stage(store))
        assert ready.staged.actions == ()
        assert ready.reserved_sequence is None
        result = cancel(store)
        assert (
            result.receipt.label == "Cancelled"
            and result.receipt.retired_sequence is None
        )
        assert store.workspace(SPACE) == state
        assert list(prepared.generation(path, operation).iterdir()) == []
        saved = prepared.plans.save(store, b"new Save", b"next")
        assert saved.capture.sequence == state.next_sequence


def test_live_substitution_before_applying_pauses_without_releasing(operation):
    store, path, work, ready, _ = operation
    source = work / "f"
    original = work.parent / "original"
    source.rename(original)
    source.write_bytes(b"unsaved")
    assert source.stat().st_ino != original.stat().st_ino
    result = cancel(store)
    assert result.receipt is None
    assert result.operation.progress.reason is PauseReason.PAIR_UNVERIFIED
    assert (
        prepared.generation(path, ready.operation) / "2"
    ).read_bytes() == b"target executable"
    assert original.read_bytes() == source.read_bytes() == b"unsaved"
    assert pins(path, ready) == set()
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"blocked", b"active")


_WORKER = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_cancelled_store import RestoreCancelledStore
with RestoreCancelledStore.open(Path(sys.argv[1]), RepositoryId(b'r'*32)) as store:
    def die(event):
        if event == sys.argv[2]:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    space, key = WorkspaceId(b'w'*16), b'original restore'
    if sys.argv[2] == 'restore-action-renamed':
        store.apply_next(space, key=key, expected_serial=2)
    else:
        store.cancel_restore(space, key=key, expected_serial=1)
"""


def _interrupt(path, cut, *, env=None):
    result = subprocess.run(
        [sys.executable, "-B", "-c", _WORKER, str(path), cut],
        capture_output=True,
        check=False,
        env=env,
        timeout=30,
    )
    assert result.returncode == -signal.SIGKILL, result.stderr
    return result.stderr


def test_cancel_after_unacknowledged_move_pauses_without_replaying_it(operation):
    store, path, work, ready, _ = operation
    begin(store, ready)
    stage = prepared.generation(path, ready.operation)
    before = (work / "convert").stat().st_ino
    after = (stage / "0").stat().st_ino
    _interrupt(path, "restore-action-renamed")
    assert (stage / "0").stat().st_ino == before
    assert (work / "convert").stat().st_ino == after
    with RestoreCancelledReader.open(path, REPO) as reader:
        assert reader.inspect_application(SPACE, KEY).acknowledged == 0
    paused = cancel(store, 2)
    assert paused.receipt is None
    assert paused.operation.progress.action is OperationAction.APPLY_PAUSE
    assert paused.operation.progress.reason is PauseReason.CANCEL_REQUESTED
    assert paused.operation.progress.serial == 3
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"blocked", b"active")
    with pytest.raises(StoreError, match="Stale"):
        store.apply_next(SPACE, key=KEY, expected_serial=2)
    assert store.resume_applying(SPACE, key=KEY, expected_serial=3).progress.serial == 4
    assert store.apply_next(SPACE, key=KEY, expected_serial=4).pair.ordinal == 0
    assert cancel(store, 2) == paused
    assert (stage / "0").stat().st_ino == before
    assert (work / "convert").stat().st_ino == after


@pytest.mark.parametrize("phase", ["applying", "materialized", "switched"])
def test_cancel_after_confirmation_resumes_the_phase_with_its_own_retry(
    operation, phase
):
    store, path, work, ready, _ = operation
    begin(store, ready)
    materialized.apply_all(store)
    if phase == "applying":
        serial, advance, resume = 7, store.materialize_restore, store.resume_applying
    else:
        materialized.materialize(store)
        if phase == "materialized":
            serial, advance, resume = 8, store.commit_restore, store.resume_commit
        else:
            store.commit_restore(SPACE, key=KEY, expected_serial=8)
            serial, advance, resume = 9, store.complete_restore, store.resume_completion
    stage = prepared.generation(path, ready.operation)
    kept = (stage / "2").stat().st_ino
    current = store.workspace(SPACE)
    paused = cancel(store, serial)
    assert paused.receipt is None
    assert paused.operation.progress.reason is PauseReason.CANCEL_REQUESTED
    assert store.workspace(SPACE) == current
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"blocked", b"active")
    with pytest.raises(StoreError, match="Stale"):
        advance(SPACE, key=KEY, expected_serial=serial)
    resumed = resume(SPACE, key=KEY, expected_serial=serial + 1)
    assert resumed.progress.serial == serial + 2
    assert resume(SPACE, key=KEY, expected_serial=serial + 1) == resumed
    outcome = advance(SPACE, key=KEY, expected_serial=serial + 2)
    assert (
        outcome.operation.progress.phase
        is {
            "applying": OperationPhase.MATERIALIZED,
            "materialized": OperationPhase.COMMITTED,
            "switched": OperationPhase.COMPLETED,
        }[phase]
    )
    assert cancel(store, serial) == paused
    assert (stage / "2").stat().st_ino == kept
    assert (stage / "2").read_bytes() == b"unsaved"
    assert (work / "f").read_bytes() == b"target executable"


def test_sql_requires_an_exact_prepared_receipt_and_terminal_event(operation):
    store, path, _, ready, _ = operation
    op = ready.operation.identity.raw
    plan = ready.staged.identity.raw
    generation = codec.encode(ready.staged.stage.value())
    insert = "INSERT INTO restore_cancelled VALUES(?,?,?,?,?)"
    args = (op, 2, 1, plan, generation)
    with closing(prepared.plans.connect(path)) as db:
        for wrong in ((op, 3, 1, plan, generation), (op, 2, 1, plan, b"foreign")):
            with pytest.raises(
                sqlite3.IntegrityError, match="Cancelled needs its exact"
            ):
                db.execute(insert, wrong)
        with pytest.raises(sqlite3.IntegrityError, match="predecessor and authority"):
            db.execute(
                "INSERT INTO restore_operation_event VALUES(?,2,'cancel','cancelled',NULL)",
                (op,),
            )
        db.execute("BEGIN IMMEDIATE")
        db.execute(insert, args)
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == [
            (op,)
        ]
        assert db.execute("SELECT * FROM restore_cancelled_pin").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
        assert db.execute("SELECT * FROM restore_cancelled").fetchall() == []
    assert cancel(store).receipt is not None
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == []
        for sql in (
            "DELETE FROM restore_cancelled",
            "UPDATE restore_cancelled SET generation=zeroblob(32)",
            "UPDATE space SET next_seq=next_seq+1",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql)


@pytest.mark.parametrize(
    "cut",
    ("restore-cancel-before-commit", "journal-sync", "restore-cancel-committed"),
)
def test_cancel_retry_after_process_death_recovers_the_exact_receipt_and_release(
    operation, tmp_path, probe, cut
):
    store, path, work, ready, _ = operation
    state = store.workspace(SPACE)
    stage_file = prepared.generation(path, ready.operation) / "2"
    inode = (work / "f").stat().st_ino
    stage_inode = stage_file.stat().st_ino
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "cancel.so"
        importlib.import_module("persistent_attachment_boundaries").compile_faults(shim)
        env.update(
            LD_PRELOAD=str(shim),
            M1B1_FAULT_FILE=str(path / "metadata.sqlite3-journal"),
            M1B1_FAULT_MODE="kill-sync",
        )
    stderr = _interrupt(path, cut, env=env)
    if cut == "journal-sync":
        assert b"SIGKILL at SQLite sync" in stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            RestoreCancelledReader.open(path, REPO)
    published = cut == "restore-cancel-committed"
    with RestoreCancelledStore.open(path, REPO) as reopened:
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute("SELECT count(*) FROM restore_cancelled").fetchone() == (
                int(published),
            )
            assert db.execute(
                "SELECT count(*) FROM restore_active_owner"
            ).fetchone() == (int(not published),)
            assert db.execute(
                "SELECT count(*) FROM restore_operation_event WHERE action='cancel'"
            ).fetchone() == (int(published),)
        assert bool(pins(path, ready)) is published
        assert reopened.workspace(SPACE) == state
        if not published:
            with pytest.raises(StoreError, match="Busy"):
                prepared.plans.save(reopened, b"blocked", b"after recovery")
        result = cancel(reopened)
        assert result.receipt.retired_sequence == ready.reserved_sequence
        assert (
            prepared.plans.save(reopened, b"next", b"after recovery").capture.sequence
            == state.next_sequence
        )
        assert cancel(reopened) == result
    with RestoreCancelledReader.open(path, REPO) as reader:
        assert reader.inspect_cancelled(SPACE, KEY) == result
    assert (work / "f").stat().st_ino == inode
    assert (work / "f").read_bytes() == b"unsaved"
    assert stage_file.stat().st_ino == stage_inode
    assert stage_file.read_bytes() == b"target executable"
