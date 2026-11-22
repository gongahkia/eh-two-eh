"""Qualify numbered Safety stages, reservation and original-serial replay."""

import importlib
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
import test_restore_committed_store as committed
import test_restore_prepared_store as prepared
import test_restore_recovery_store as recovery
import test_restore_safety_store as safety
from yeokcham import codec
from yeokcham.object_files import StoreError
from yeokcham.private_store import MAX_SEQUENCE
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_operation_progress import OperationPhase
from yeokcham.restore_safety_ready_store import (
    RestoreSafetyReadyReader,
    RestoreSafetyReadyStore,
)
from yeokcham.restore_stage import PrivateStage

REPO, SPACE, KEY = prepared.REPO, prepared.SPACE, prepared.KEY
probe = prepared.probe


@pytest.fixture
def confirmed(tmp_path):
    for store, path, work, original, _, _, _ in prepared.make_operation(
        tmp_path, RestoreSafetyReadyStore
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
        (work / "unexpected").write_bytes(b"preserve me first")
        plan = safety.prepare(store)
        choice = recovery.begin(store, plan.draft)
        yield store, path, work, prepared.generation(path, original), plan, choice


def publish(store, serial=5, key=KEY):
    return store.publish_safety_stage(SPACE, key=key, expected_serial=serial)


def test_numbered_stage_and_exact_reservation_keep_live_work_and_history_in_place(
    confirmed,
):
    store, path, work, earlier, plan, choice = confirmed
    state = store.workspace(SPACE)
    with RestoreSafetyReadyReader.open(path, REPO) as reader:
        history = reader.history(SPACE)
        assert reader.inspect_safety_ready(SPACE, KEY, 5) is None
    candidate = safety.slot_directory(earlier, plan)
    numbered = earlier.with_name("1")
    stage_inodes = (candidate.stat().st_ino, (candidate / "0").stat().st_ino)
    original = earlier / "0" / "original-link"
    live = work / "unexpected"
    untouched = (
        original.lstat().st_ino,
        live.stat().st_ino,
        (work / "convert").stat().st_ino,
    )
    with pytest.raises(StoreError, match="Stale"):
        publish(store, 4)
    with pytest.raises(StoreError, match="original key"):
        publish(store, key=b"other key")
    assert candidate.is_dir() and not numbered.exists()
    ready = publish(store)
    assert ready.operation.progress.projection() == (
        6,
        "recovery-safety-ready",
        "recovery",
        None,
    )
    assert ready.plan == plan
    assert ready.reserved_sequence == state.next_sequence
    next_state = store.workspace(SPACE)
    assert next_state.cursor == state.cursor and next_state.version == state.version
    assert next_state.next_sequence == state.next_sequence + 1
    assert not candidate.exists()
    assert stage_inodes == (numbered.stat().st_ino, (numbered / "0").stat().st_ino)
    assert os.readlink(numbered / "0" / "original-link") == "../f"
    assert untouched == (
        original.lstat().st_ino,
        live.stat().st_ino,
        (work / "convert").stat().st_ino,
    )
    assert live.read_bytes() == b"preserve me first"
    assert (work / "convert").read_bytes() == b"directory becomes file"
    with RestoreSafetyReadyReader.open(path, REPO) as reader:
        assert reader.inspect_safety_ready(SPACE, KEY, 5) == ready
        assert reader.inspect_safety_ready(SPACE, KEY, 6) is None
        assert reader.inspect_safety_ready(SPACE, b"other key", 5) is None
        assert reader.inspect_recovery_generation(SPACE, KEY, 1) == choice
        assert reader.inspect_application(SPACE, KEY).classification is None
        assert reader.history(SPACE) == history
        assert (
            reader.read_recovery_tree(SPACE, KEY, 4, max_file_bytes=100)[
                b"unexpected",
            ].data
            == b"preserve me first"
        )
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute(
            "SELECT generation,reserved_seq,observed,parent_seq FROM restore_safety_ready"
        ).fetchall() == [
            (
                1,
                state.next_sequence,
                plan.draft.observed_state.raw,
                state.cursor.sequence,
            )
        ]
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == [
            (ready.operation.identity.raw,)
        ]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"blocked", b"same Space")
    with pytest.raises(StoreError, match="RecoveryRequired"):
        store.apply_next(SPACE, key=KEY, expected_serial=6)
    assert recovery.begin(store, plan.draft) == choice
    live.write_bytes(b"later private work")
    assert publish(store) == ready
    assert store.workspace(SPACE) == next_state


@pytest.mark.parametrize("which", ("live", "occupied", "same-bytes candidate"))
def test_mismatched_placement_or_preimage_consumes_no_reservation(confirmed, which):
    store, path, work, earlier, plan, choice = confirmed
    state = store.workspace(SPACE)
    candidate = safety.slot_directory(earlier, plan)
    numbered = earlier.with_name("1")
    if which == "live":
        (work / "unexpected").write_bytes(b"newer work")
    elif which == "occupied":
        numbered.mkdir(mode=0o700)
        (numbered / "foreign").write_bytes(b"preserve this too")
    else:
        slot = candidate / "0"
        slot.rename(earlier.parent / "substituted")
        slot.mkdir(mode=0o700)
        (slot / "original-link").symlink_to("../f")
    with pytest.raises(StoreError):
        publish(store)
    assert store.workspace(SPACE) == state
    assert candidate.is_dir()
    if which == "occupied":
        assert (numbered / "foreign").read_bytes() == b"preserve this too"
    else:
        assert not numbered.exists()
    with RestoreSafetyReadyReader.open(path, REPO) as reader:
        assert reader.inspect_operation(SPACE, KEY) == choice.operation
        assert reader.inspect_safety_ready(SPACE, KEY, 5) is None


def test_later_recovery_burns_old_reservation_and_can_finish_keep(confirmed):
    store, path, work, earlier, _, _ = confirmed
    one = publish(store)
    store.pause_recovery(SPACE, key=KEY, expected_serial=6)
    (work / "unexpected").write_bytes(b"different private work")
    two_plan = safety.prepare(store, 7)
    two = recovery.begin(store, two_plan.draft)
    two_ready = publish(store, two.operation.progress.serial)
    assert two_ready.reserved_sequence == one.reserved_sequence + 1
    assert earlier.with_name("1").is_dir() and earlier.with_name("2").is_dir()
    assert publish(store) == one

    store.pause_recovery(SPACE, key=KEY, expected_serial=9)
    keep = recovery.prepare(store, 10)
    recovery.begin(store, keep)
    store.keep_current_files(SPACE, key=KEY, expected_serial=11)
    switched = store.commit_restore(SPACE, key=KEY, expected_serial=12)
    assert switched.receipt.target.identity.sequence == two_ready.reserved_sequence + 1
    done = store.complete_restore(SPACE, key=KEY, expected_serial=13)
    assert done.operation.progress.phase is OperationPhase.COMPLETED
    with RestoreSafetyReadyReader.open(path, REPO) as reader:
        history = reader.history(SPACE)
        assert not {one.reserved_sequence, two_ready.reserved_sequence} & {
            save.identity.sequence for save in history
        }
        assert reader.inspect_completed(SPACE, KEY) == done
        assert reader.inspect_safety_ready(SPACE, KEY, 5) == one
        assert reader.inspect_safety_ready(SPACE, KEY, 8) == two_ready
    assert publish(store) == one
    assert (work / "unexpected").read_bytes() == b"different private work"


@pytest.mark.parametrize(
    "source", (b"baseline", b"original safety", b"distinct recovery")
)
def test_reserves_only_if_needed_at_last_available_sequence(tmp_path, probe, source):
    path, live, provisioning = (
        tmp_path / name for name in ("store", "live", "provision")
    )
    live.mkdir(mode=0o700)
    provisioning.mkdir(mode=0o700)
    with RestoreSafetyReadyStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        attachment = store.attach(
            SPACE,
            parent=live,
            staging=provisioning,
            leaf=b"report",
            key=b"attach",
            token=prepared.AttachmentToken(b"t" * 16),
        )
        target = prepared.plans.save(store, b"earlier", b"target")
        baseline = prepared.plans.save(store, b"baseline", b"baseline")
        committed.set_space_counter(path, "next_seq", MAX_SEQUENCE - 2)
        store.record_plan(
            expected=store.workspace(SPACE),
            attachment=attachment,
            target=target.capture,
            target_state=target.snapshot,
            key=KEY,
        )
        store.start_operation(SPACE, key=KEY)
        live_file = live / "report" / "f"
        live_file.write_bytes(b"original safety")
        store.retain_state(
            SPACE, key=KEY, capture_key=prepared.CHECKPOINT, expected_serial=0
        )
        prepared.prepare(store, prepared.stage(store))
        live_file.write_bytes(b"pause before applying")
        assert store.cancel_restore(SPACE, key=KEY, expected_serial=1).receipt is None
        live_file.write_bytes(source)
        plan = safety.prepare(store, 2)
        confirmed = recovery.begin(store, plan.draft)
        ready = publish(store, confirmed.operation.progress.serial)
        distinct = source == b"distinct recovery"
        assert ready.reserved_sequence == (MAX_SEQUENCE - 1 if distinct else None)
        state = store.workspace(SPACE)
        assert state.cursor == baseline.capture
        assert state.next_sequence == (None if distinct else MAX_SEQUENCE - 1)
        assert live_file.read_bytes() == source
        if distinct:
            store.pause_recovery(SPACE, key=KEY, expected_serial=4)
            with pytest.raises(StoreError, match="Exhausted"):
                safety.prepare(store, 5)
            live_file.write_bytes(b"baseline")
            second = safety.prepare(store, 5)
            recovery.begin(store, second.draft)
            assert publish(store, 6).reserved_sequence is None
            assert store.workspace(SPACE) == state


def test_live_edit_during_numbering_leaves_stage_owned_without_reservation(
    confirmed, monkeypatch
):
    store, path, work, earlier, plan, choice = confirmed
    initial = store.workspace(SPACE)
    publish_stage = PrivateStage.publish

    def change_live(*args, **kwargs):
        publish_stage(*args, **kwargs)
        (work / "unexpected").write_bytes(b"edit after the rename")

    with monkeypatch.context() as patch:
        patch.setattr(PrivateStage, "publish", change_live)
        with pytest.raises(StoreError, match="Stale"):
            publish(store)
    assert earlier.with_name("1").is_dir()
    assert store.workspace(SPACE) == initial
    with RestoreSafetyReadyReader.open(path, REPO) as reader:
        assert reader.inspect_safety_ready(SPACE, KEY, 5) is None
        assert reader.inspect_operation(SPACE, KEY) == choice.operation
    with pytest.raises(StoreError, match="Stale"):
        publish(store)
    store.pause_recovery(SPACE, key=KEY, expected_serial=5)
    newer = safety.prepare(store, 6)
    recovery.begin(store, newer.draft)
    assert newer.draft.observed_state != plan.draft.observed_state
    assert publish(store, 7).reserved_sequence == initial.next_sequence
    assert earlier.with_name("1").is_dir()
    assert earlier.with_name("2").is_dir()
    assert (work / "unexpected").read_bytes() == b"edit after the rename"


def test_sql_reservation_and_receipt_share_the_exact_event(confirmed):
    store, path, _, _, plan, choice = confirmed
    state = store.workspace(SPACE)
    op = choice.operation.identity.raw
    exact = (
        op,
        1,
        6,
        plan.intent.identity.raw,
        codec.encode(plan.stage.value()),
        plan.staged_digest,
        plan.draft.observed_state.raw,
        state.cursor.sequence,
        state.next_sequence,
    )
    stage_row = "INSERT INTO restore_safety_ready VALUES(?,?,?,?,?,?,?,?,?)"
    event_row = "INSERT INTO restore_operation_event VALUES(?,6,'recovery-safety-ready','recovery',NULL)"
    with closing(prepared.plans.connect(path)) as db:
        for args in (
            (*exact[:-1], None),
            (*exact[:-1], state.next_sequence + 1),
            (*exact[:4], b"foreign native", *exact[5:]),
            (*exact[:6], b"x" * 32, *exact[7:]),
        ):
            with pytest.raises(sqlite3.IntegrityError, match="exact confirmed plan"):
                db.execute(stage_row, args)
        with pytest.raises(sqlite3.IntegrityError, match="exact predecessor"):
            db.execute(event_row, (op,))
        db.execute("BEGIN IMMEDIATE")
        db.execute(stage_row, exact)
        assert db.execute(
            "SELECT next_seq FROM space WHERE id=?", (SPACE.raw,)
        ).fetchone() == (state.next_sequence + 1,)
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
        assert not db.execute("SELECT * FROM restore_safety_ready").fetchall()
    assert store.workspace(SPACE) == state
    publish(store)
    with closing(prepared.plans.connect(path)) as db:
        for statement in (
            "DELETE FROM restore_safety_ready",
            "UPDATE restore_safety_ready SET reserved_seq=NULL",
        ):
            with pytest.raises(
                sqlite3.IntegrityError, match="Safety stage publication"
            ):
                db.execute(statement)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


_WORKER = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_safety_ready_store import RestoreSafetyReadyStore

path, owner, cut = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
with RestoreSafetyReadyStore.open(path, RepositoryId(b'r'*32)) as store:
    def kill(event):
        if event == cut:
            os.kill(os.getpid(), signal.SIGKILL)

    if cut == 'rename-before-sync':
        owner_inode = owner.stat().st_ino
        fsync = os.fsync
        def kill_after_rename(fd):
            if os.fstat(fd).st_ino == owner_inode and (owner / '1').is_dir():
                os.kill(os.getpid(), signal.SIGKILL)
            fsync(fd)
        os.fsync = kill_after_rename
    else:
        store._metadata._event = kill
    store.publish_safety_stage(WorkspaceId(b'w'*16), key=b'original restore', expected_serial=5)
"""


@pytest.mark.parametrize(
    "cut",
    (
        "rename-before-sync",
        "restore-safety-ready-before-commit",
        "journal-sync",
        "restore-safety-ready-committed",
    ),
)
def test_publish_replays_interrupted_rename_and_reservation(
    confirmed, tmp_path, probe, cut
):
    store, path, work, earlier, plan, choice = confirmed
    initial = store.workspace(SPACE)
    candidate = safety.slot_directory(earlier, plan)
    numbered = earlier.with_name("1")
    expected_inode = candidate.stat().st_ino
    live, earlier_link = work / "unexpected", earlier / "0" / "original-link"
    inodes = live.stat().st_ino, earlier_link.lstat().st_ino
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "ready.so"
        importlib.import_module("persistent_attachment_boundaries").compile_faults(shim)
        env.update(
            LD_PRELOAD=str(shim),
            M1B1_FAULT_FILE=str(path / "metadata.sqlite3-journal"),
            M1B1_FAULT_MODE="kill-sync",
        )
    worker = subprocess.run(
        [sys.executable, "-B", "-c", _WORKER, str(path), str(earlier.parent), cut],
        env=env,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert worker.returncode == -signal.SIGKILL, worker.stderr
    if cut == "journal-sync":
        assert b"SIGKILL at SQLite sync" in worker.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            RestoreSafetyReadyReader.open(path, REPO)
    assert not candidate.exists() and numbered.stat().st_ino == expected_inode
    committed_cut = cut == "restore-safety-ready-committed"
    with RestoreSafetyReadyStore.open(path, REPO) as reopened:
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute(
                "SELECT count(*) FROM restore_safety_ready"
            ).fetchone() == (int(committed_cut),)
            assert db.execute(
                "SELECT operation FROM restore_active_owner"
            ).fetchall() == [(choice.operation.identity.raw,)]
        assert reopened.workspace(SPACE).next_sequence == initial.next_sequence + int(
            committed_cut
        )
        ready = publish(reopened)
        assert ready.reserved_sequence == initial.next_sequence
        assert publish(reopened) == ready
        assert reopened.workspace(SPACE).next_sequence == initial.next_sequence + 1
    with RestoreSafetyReadyReader.open(path, REPO) as reader:
        assert reader.inspect_safety_ready(SPACE, KEY, 5) == ready
    assert numbered.stat().st_ino == expected_inode
    assert inodes == (live.stat().st_ino, earlier_link.lstat().st_ino)
    assert live.read_bytes() == b"preserve me first"
