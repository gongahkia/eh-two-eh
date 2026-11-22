"""Exercise staged Restore safety State without moving live files."""

import importlib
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
from yeokcham import codec
from yeokcham.object_files import StoreError
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_operation_progress import OperationPhase
from yeokcham.restore_recovery_control import RecoveryIntent, RecoveryMode
from yeokcham.restore_safety_store import RestoreSafetyReader, RestoreSafetyStore

REPO, SPACE, KEY = prepared.REPO, prepared.SPACE, prepared.KEY
probe = prepared.probe


@pytest.fixture
def paused(tmp_path):
    for store, path, work, original, _, checkpoint, _ in prepared.make_operation(
        tmp_path, RestoreSafetyStore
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
        pair = store.apply_next(SPACE, key=KEY, expected_serial=2).pair
        operation = store.cancel_restore(SPACE, key=KEY, expected_serial=3).operation
        assert operation.progress.phase is OperationPhase.PAUSED
        yield (
            store,
            path,
            work,
            prepared.generation(path, original),
            operation,
            checkpoint,
            pair,
        )


def prepare(store, serial=4):
    return store.prepare_restore_safety(SPACE, key=KEY, expected_serial=serial)


def slot_directory(stage, plan):
    return stage.with_name(os.fsdecode(plan.candidate))


def test_plan_pins_unexpected_work_and_confirms_exact_actions_without_moves(paused):
    store, path, work, stage, operation, checkpoint, pair = paused
    expected_space = store.workspace(SPACE)
    with RestoreSafetyReader.open(path, REPO) as reader:
        expected_history = reader.history(SPACE)
    (work / "unexpected").mkdir()
    unexpected = work / "unexpected" / "note"
    unexpected.write_bytes(b"work during the pause")
    (work / "f").write_bytes(b"another edit")
    (work / "remove").rename(stage / "additional originals")
    original = stage / "0" / "original-link"
    originals = (
        work / "convert",
        work / "f",
        unexpected,
        original,
        stage / "additional originals",
    )
    inodes = [node.lstat().st_ino for node in originals]

    plan = prepare(store)
    assert plan.intent.mode is RecoveryMode.RESTORE_SAFETY
    assert plan.intent.safety == plan.intent.result == checkpoint.working
    assert plan.draft.observed_state != plan.intent.result
    assert plan.intent.generation == 1 and plan.intent.paused_serial == 4
    assert plan.intent.operation == operation.identity
    assert plan.intent.evidence == tuple(
        sorted((pair.digest, plan.draft.stage_digest, plan.staged_digest))
    )
    assert RecoveryIntent.decode(plan.intent.encode()) == plan.intent
    assert codec.decode(plan.intent.encode())[14] == [
        codec.decode(raw) for raw in plan.intent.actions
    ]
    assert plan.intent.affected == (
        (b"convert",),
        (b"convert", b"original-link"),
        (b"f",),
        (b"remove",),
        (b"remove", b"only-copy"),
        (b"unexpected",),
        (b"unexpected", b"note"),
    )
    actions = [codec.decode(raw) for raw in plan.intent.actions]
    assert [(action[5], action[11]) for action in actions] == [
        ([b"convert"], 1),
        ([b"f"], 1),
        ([b"remove"], 0),
        ([b"unexpected"], 2),
    ]
    for ordinal, action in enumerate(actions):
        assert action[2:5] == [operation.identity.raw, 1, ordinal]
        slot = [plan.stage.value(), str(ordinal).encode("ascii")]
        assert action[9:11] == [
            None if action[8] is None else slot,
            None if action[7] is None else slot,
        ]
    candidate = slot_directory(stage, plan)
    assert {child.name for child in candidate.iterdir()} == {"0", "1", "2"}
    assert os.readlink(candidate / "0" / "original-link") == "../f"
    assert (candidate / "1").read_bytes() == b"unsaved"
    assert (candidate / "2" / "only-copy").read_bytes() == b"precious"
    assert not stage.with_name("1").exists()
    assert prepare(store) == plan
    with RestoreSafetyReader.open(path, REPO) as reader:
        assert reader.inspect_safety_plan(SPACE, KEY, 4) == plan
        assert reader.inspect_safety_plan(SPACE, b"different key", 4) is None
        assert reader.inspect_operation(SPACE, KEY) == operation
        assert reader.inspect_recovery_generation(SPACE, KEY, 1) is None
        live = reader.read_recovery_tree(SPACE, KEY, 4, max_file_bytes=100)
        kept = reader.read_recovery_tree(
            SPACE, KEY, 4, earlier_stage=True, max_file_bytes=100
        )
        assert live[b"unexpected", b"note"].data == b"work during the pause"
        assert live[b"f",].data == b"another edit"
        assert kept[b"0", b"original-link"].data == b"../f"
        assert kept[b"additional originals", b"only-copy"].data == b"precious"
    confirm = recovery.confirm(plan.draft)
    for wrong in (replace(confirm, nonce=b"x" * 16), replace(confirm, generation=2)):
        with pytest.raises(StoreError, match="RequestMismatch"):
            store.begin_recovery(SPACE, key=KEY, expected_serial=4, confirmation=wrong)
    with pytest.raises(StoreError):
        store.begin_recovery(
            SPACE, key=b"different key", expected_serial=4, confirmation=confirm
        )
    with pytest.raises(StoreError):
        store.begin_recovery(SPACE, key=KEY, expected_serial=3, confirmation=confirm)
    with pytest.raises(StoreError, match="RequestMismatch"):
        recovery.prepare(store)
    generation = recovery.begin(store, plan.draft)
    assert generation.operation.progress.projection() == (
        5,
        "recover-safety",
        "recovery",
        None,
    )
    assert store.workspace(SPACE) == expected_space
    assert [node.lstat().st_ino for node in originals] == inodes
    assert not (work / "remove").exists()
    assert not stage.with_name("1").exists()
    with RestoreSafetyReader.open(path, REPO) as reader:
        assert reader.history(SPACE) == expected_history
        assert reader.inspect_recovery_generation(SPACE, KEY, 1) == generation
        assert reader.inspect_application(SPACE, KEY).classification is None
        assert reader.inspect_pair(SPACE, KEY, 0) == pair
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"blocked", b"same Space")
    with pytest.raises(StoreError, match="RecoveryRequired"):
        store.apply_next(SPACE, key=KEY, expected_serial=5)
    with pytest.raises(StoreError):
        store.keep_current_files(SPACE, key=KEY, expected_serial=5)
    with closing(prepared.plans.connect(path)) as db:
        roots = set(
            db.execute(
                "SELECT role,root FROM restore_operation_root WHERE operation=?",
                (operation.identity.raw,),
            )
        )
        assert {
            ("safety-stage", plan.staged_state.raw),
            ("safety-stage-evidence", plan.staged_evidence.raw),
            ("recovery-live", plan.draft.observed_state.raw),
            ("recovery-stage", plan.draft.stage_state.raw),
        } <= roots
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == [
            (operation.identity.raw,)
        ]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

    store.pause_recovery(SPACE, key=KEY, expected_serial=5)
    unexpected.write_bytes(b"later edit")
    assert recovery.begin(store, plan.draft) == generation
    assert prepare(store) == plan
    next_plan = prepare(store, 6)
    assert next_plan.intent.generation == 2
    assert plan.intent.identity.raw in next_plan.intent.evidence
    assert next_plan.draft.observed_state != plan.draft.observed_state


@pytest.mark.parametrize(
    "changed", ("live", "candidate", "same bytes", "numbered stage")
)
def test_stale_plan_cannot_confirm_and_can_be_refreshed(paused, changed):
    store, path, work, stage, operation, _, _ = paused
    old = prepare(store)
    candidate = slot_directory(stage, old)
    numerical = stage.with_name("1")
    if changed == "live":
        (work / "new work").write_bytes(b"preserve all of this")
    elif changed == "candidate":
        (candidate / ".git").write_bytes(b"unknown private entry")
    elif changed == "same bytes":
        slot = candidate / "0"
        previous = stage.parent / "substituted"
        slot.rename(previous)
        slot.mkdir(mode=0o700)
        (slot / "original-link").symlink_to(os.readlink(previous / "original-link"))
    else:
        numerical.mkdir(mode=0o700)
    with pytest.raises(StoreError):
        recovery.begin(store, old.draft)
    with RestoreSafetyReader.open(path, REPO) as reader:
        assert reader.inspect_operation(SPACE, KEY) == operation
        assert reader.inspect_safety_plan(SPACE, KEY, 4) == old
        assert reader.inspect_recovery_generation(SPACE, KEY, 1) is None
    if changed == "numbered stage":
        with pytest.raises(StoreError, match="unowned restore generation"):
            prepare(
                store,
                store.pause_recovery(SPACE, key=KEY, expected_serial=4).progress.serial,
            )
        numerical.rmdir()
    else:
        store.pause_recovery(SPACE, key=KEY, expected_serial=4)
    fresh = prepare(store, 5)
    assert fresh.intent.generation == old.intent.generation
    assert fresh.candidate != old.candidate
    assert candidate.is_dir()
    if changed == "same bytes":
        assert os.readlink(previous / "original-link") == "../f"
    assert recovery.begin(store, fresh.draft).operation.progress.serial == 6
    with pytest.raises(StoreError, match="Stale"):
        recovery.begin(store, old.draft)


def test_sql_requires_the_exact_stage_and_mode_specific_confirmation(paused):
    store, path, _, _, operation, _, _ = paused
    plan = prepare(store)
    confirmation = recovery.confirm(plan.draft)
    op = operation.identity.raw
    args = (
        op,
        1,
        5,
        4,
        plan.intent.identity.raw,
        plan.intent.nonce,
        confirmation.encode(REPO, SPACE),
    )
    with closing(prepared.plans.connect(path)) as db:
        with pytest.raises(sqlite3.IntegrityError, match="predecessor and authority"):
            db.execute(
                "INSERT INTO restore_operation_event VALUES(?,5,'recover-safety','recovery',NULL)",
                (op,),
            )
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT INTO restore_recovery_generation VALUES(?,?,?,?,?,?,?)", args
        )
        with pytest.raises(sqlite3.IntegrityError, match="predecessor and authority"):
            db.execute(
                "INSERT INTO restore_operation_event VALUES(?,5,'recover','recovery',NULL)",
                (op,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
        for expression in (
            "DELETE FROM restore_safety_stage",
            "UPDATE restore_safety_stage SET evidence=zeroblob(32)",
        ):
            with pytest.raises(
                sqlite3.IntegrityError, match="Restore safety State stage"
            ):
                db.execute(expression)
    recovery.begin(store, plan.draft)
    store.pause_recovery(SPACE, key=KEY, expected_serial=5)
    with closing(prepared.plans.connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """INSERT INTO restore_recovery_intent
               SELECT operation,6,2,plan,?,observed,safety,observation_digest,observation,
                      stage_state,stage_digest,stage_evidence,nonce,wire,mode,?
               FROM restore_recovery_intent WHERE operation=? AND paused_serial=4""",
            (b"x" * 32, b"x" * 32, op),
        )
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_keep_current_can_finish_after_a_safety_plan_and_retain_its_pins(paused):
    store, path, work, stage, operation, _, _ = paused
    unexpected = work / "unsaved"
    unexpected.write_bytes(b"working bytes before either choice")
    safety = prepare(store)
    recovery.begin(store, safety.draft)
    store.pause_recovery(SPACE, key=KEY, expected_serial=5)

    keep = recovery.prepare(store, 6)
    assert keep.intent.mode is RecoveryMode.KEEP_CURRENT
    assert keep.intent.generation == 2
    assert safety.intent.identity.raw in keep.intent.evidence
    recovery.begin(store, keep)
    store.keep_current_files(SPACE, key=KEY, expected_serial=7)
    store.commit_restore(SPACE, key=KEY, expected_serial=8)
    done = store.complete_restore(SPACE, key=KEY, expected_serial=9)
    assert done.operation.progress.phase is OperationPhase.COMPLETED
    assert unexpected.read_bytes() == b"working bytes before either choice"
    assert slot_directory(stage, safety).is_dir()
    with closing(prepared.plans.connect(path)) as db:
        roots = set(
            db.execute(
                "SELECT role,root FROM restore_completed_pin WHERE operation=?",
                (operation.identity.raw,),
            )
        )
        assert ("safety-stage", safety.staged_state.raw) in roots
        assert ("safety-stage-evidence", safety.staged_evidence.raw) in roots
        assert not db.execute("SELECT * FROM restore_active_owner").fetchall()


_WORKER = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_recovery_control import RecoveryConfirmation
from yeokcham.restore_safety_store import RestoreSafetyReader, RestoreSafetyStore
path, cut = Path(sys.argv[1]), sys.argv[2]
repo, space, key = RepositoryId(b'r'*32), WorkspaceId(b'w'*16), b'original restore'
if not cut.startswith('restore-safety-draft-'):
    with RestoreSafetyReader.open(path, repo) as reader:
        intent = reader.inspect_safety_plan(space, key, 4).intent
with RestoreSafetyStore.open(path, repo) as store:
    def die(event):
        if event == cut:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    if cut.startswith('restore-safety-draft-'):
        store.prepare_restore_safety(space, key=key, expected_serial=4)
    else:
        confirmation = RecoveryConfirmation(intent.operation, intent.generation,
                                            intent.identity, intent.nonce)
        store.begin_recovery(space, key=key, expected_serial=4, confirmation=confirmation)
"""


@pytest.mark.parametrize(
    "cut",
    (
        "restore-safety-draft-before-commit",
        "restore-safety-draft-committed",
        "journal-sync",
        "restore-recovery-committed",
    ),
)
def test_safety_retries_interruption_with_original_owner(paused, tmp_path, probe, cut):
    store, path, work, stage, state, _, _ = paused
    unexpected = work / "new work"
    unexpected.write_bytes(b"keep this")
    kept = stage / "0" / "original-link"
    live_inode, retained_inode = unexpected.stat().st_ino, kept.lstat().st_ino
    plan = None if cut.startswith("restore-safety-draft-") else prepare(store)
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "recovery.so"
        importlib.import_module("persistent_attachment_boundaries").compile_faults(shim)
        env.update(
            LD_PRELOAD=str(shim),
            M1B1_FAULT_FILE=str(path / "metadata.sqlite3-journal"),
            M1B1_FAULT_MODE="kill-sync",
        )
    worker = subprocess.run(
        [sys.executable, "-B", "-c", _WORKER, str(path), cut],
        capture_output=True,
        check=False,
        env=env,
        timeout=30,
    )
    assert worker.returncode == -signal.SIGKILL, worker.stderr
    if cut == "journal-sync":
        assert b"SIGKILL at SQLite sync" in worker.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            RestoreSafetyReader.open(path, REPO)
    abandoned = set(stage.parent.glob("candidate-*"))
    assert len(abandoned) == 1
    with RestoreSafetyStore.open(path, REPO) as reopened:
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute(
                "SELECT operation FROM restore_active_owner"
            ).fetchall() == [(state.identity.raw,)]
            assert db.execute(
                "SELECT count(*) FROM restore_safety_stage"
            ).fetchone() == (int(cut != "restore-safety-draft-before-commit"),)
            expected = int(cut == "restore-recovery-committed")
            assert db.execute(
                "SELECT count(*) FROM restore_recovery_generation"
            ).fetchone() == (expected,)
            assert db.execute(
                "SELECT count(*) FROM restore_operation_event WHERE action='recover-safety'"
            ).fetchone() == (expected,)
        replay = prepare(reopened)
        assert plan is None or replay == plan
        if cut == "restore-safety-draft-before-commit":
            assert slot_directory(stage, replay) not in abandoned
            assert all(candidate.is_dir() for candidate in abandoned)
        else:
            assert slot_directory(stage, replay) in abandoned
        confirmed = recovery.begin(reopened, replay.draft)
        assert confirmed.operation.progress.serial == 5
        assert recovery.begin(reopened, replay.draft) == confirmed
    with RestoreSafetyReader.open(path, REPO) as reader:
        assert reader.inspect_recovery_generation(SPACE, KEY, 1) == confirmed
    assert (
        unexpected.read_bytes() == b"keep this"
        and unexpected.stat().st_ino == live_inode
    )
    assert kept.lstat().st_ino == retained_inode
