"""Exercise Recovery admission from a partially applied restore."""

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
from yeokcham import codec
from yeokcham.object_files import StoreError
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_operation_progress import OperationAction, OperationPhase
from yeokcham.restore_recovery_control import RecoveryConfirmation, RecoveryIntent
from yeokcham.restore_recovery_store import RestoreRecoveryReader, RestoreRecoveryStore

REPO, SPACE, KEY = prepared.REPO, prepared.SPACE, prepared.KEY
probe = prepared.probe


@pytest.fixture
def paused(tmp_path):
    for store, path, work, original, _, checkpoint, _ in prepared.make_operation(
        tmp_path, RestoreRecoveryStore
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
        state = store.cancel_restore(SPACE, key=KEY, expected_serial=3).operation
        assert state.progress.phase is OperationPhase.PAUSED
        stage = prepared.generation(path, original)
        yield store, path, work, stage, state, staged, checkpoint, pair


def prepare(store, serial=4):
    return store.prepare_recovery(SPACE, key=KEY, expected_serial=serial)


def confirm(draft):
    intent = draft.intent
    return RecoveryConfirmation(
        intent.operation, intent.generation, intent.identity, intent.nonce
    )


def begin(store, draft):
    return store.begin_recovery(
        SPACE,
        key=KEY,
        expected_serial=draft.intent.paused_serial,
        confirmation=confirm(draft),
    )


def test_recovery_pins_actual_live_work_and_changed_displaced_originals(paused):
    store, path, work, stage, state, staged, checkpoint, pair = paused
    (work / "unexpected").write_bytes(b"user work during pause")
    (stage / "0" / "unexpected retained").write_bytes(b"new retained bytes")
    root = store.workspace(SPACE)
    retained = stage / "0" / "original-link"
    inode = retained.lstat().st_ino

    draft = prepare(store)
    assert draft.intent.generation == 1
    assert draft.intent.operation == state.identity
    assert draft.intent.original_plan == staged.identity
    assert draft.intent.safety == checkpoint.working
    assert draft.intent.evidence == tuple(sorted((pair.digest, draft.stage_digest)))
    assert RecoveryIntent.decode(draft.intent.encode()) == draft.intent
    wire = codec.decode(draft.intent.encode())
    assert wire[8] == 0 and wire[13:15] == [[], []]
    assert prepare(store) == draft
    with RestoreRecoveryReader.open(path, REPO) as reader:
        assert reader.inspect_operation(SPACE, KEY) == state
        assert reader.inspect_recovery_intent(SPACE, KEY, 4) == draft
        assert reader.inspect_recovery_generation(SPACE, KEY, 1) is None
        live = reader.read_recovery_tree(SPACE, KEY, 4, max_file_bytes=200)
        kept = reader.read_recovery_tree(
            SPACE, KEY, 4, earlier_stage=True, max_file_bytes=200
        )
        assert live[b"unexpected",].data == b"user work during pause"
        assert kept[b"0", b"unexpected retained"].data == b"new retained bytes"
        assert kept[b"0", b"original-link"].data == b"../f"
    with pytest.raises(StoreError, match="RequestMismatch"):
        store.begin_recovery(
            SPACE,
            key=KEY,
            expected_serial=4,
            confirmation=replace(confirm(draft), nonce=b"x" * 16),
        )
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"ordinary", b"blocked")
    generation = begin(store, draft)
    assert generation.operation.progress.phase is OperationPhase.RECOVERY
    assert generation.operation.progress.serial == 5
    assert store.workspace(SPACE) == root
    assert retained.lstat().st_ino == inode
    assert (work / "unexpected").read_bytes() == b"user work during pause"
    assert (stage / "0" / "unexpected retained").read_bytes() == b"new retained bytes"
    with RestoreRecoveryReader.open(path, REPO) as reader:
        assert reader.inspect_recovery_generation(SPACE, KEY, 1) == generation
        assert reader.inspect_application(SPACE, KEY).classification is None
        assert reader.inspect_pair(SPACE, KEY, 0) == pair
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == [
            (state.identity.raw,)
        ]
        assert {
            row[0] for row in db.execute("SELECT role FROM restore_recovery_pin")
        } == {
            "recovery-live",
            "recovery-stage",
            "recovery-observation",
            "recovery-stage-evidence",
        }
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"ordinary", b"still blocked")
    with pytest.raises(StoreError, match="RecoveryRequired"):
        store.apply_next(SPACE, key=KEY, expected_serial=5)
    (work / "unexpected").write_bytes(b"later edit")
    assert begin(store, draft) == generation
    assert prepare(store) == draft


def test_stale_proposal_can_be_replaced_and_only_confirmation_allocates_generation(
    paused,
):
    store, path, work, stage, state, _, _, _ = paused
    old = prepare(store)
    (stage / "0" / "changed").write_bytes(b"fresh earlier-stage data")
    with pytest.raises(StoreError, match="Stale"):
        begin(store, old)
    assert prepare(store) == old
    refresh = store.pause_recovery(SPACE, key=KEY, expected_serial=4)
    assert refresh.progress.action is OperationAction.RECOVERY_PAUSE
    fresh = prepare(store, 5)
    assert fresh.intent.generation == 1
    assert fresh.stage_state != old.stage_state
    one = begin(store, fresh)
    assert one.operation.progress.serial == 6
    with pytest.raises(StoreError, match="Stale"):
        begin(store, old)
    pause = store.pause_recovery(SPACE, key=KEY, expected_serial=6)
    assert pause.progress.serial == 7
    (work / "more work").write_bytes(b"still owned")
    next_draft = prepare(store, 7)
    assert next_draft.intent.generation == 2
    assert fresh.intent.identity.raw in next_draft.intent.evidence
    two = begin(store, next_draft)
    assert two.operation.identity == one.operation.identity == state.identity
    assert store.pause_recovery(SPACE, key=KEY, expected_serial=6) == pause
    with RestoreRecoveryReader.open(path, REPO) as reader:
        assert reader.inspect_recovery_generation(SPACE, KEY, 1) == one
        assert reader.inspect_recovery_generation(SPACE, KEY, 2) == two
        assert reader.inspect_recovery_intent(SPACE, KEY, 4) == old
        assert (
            reader.read_recovery_tree(
                SPACE, KEY, 5, earlier_stage=True, max_file_bytes=100
            )[b"0", b"changed"].data
            == b"fresh earlier-stage data"
        )


def test_missing_original_or_unverified_private_name_keeps_pause(paused):
    store, path, work, stage, state, _, _, _ = paused
    displaced = stage / "0" / "original-link"
    misplaced = work.parent / "unlocated"
    displaced.rename(misplaced)
    with pytest.raises(StoreError, match="unlocated displaced original"):
        prepare(store)
    misplaced.rename(displaced)
    unexpected = stage / ".git"
    unexpected.write_bytes(b"unverified private entry")
    with pytest.raises(StoreError, match="unverified entry"):
        prepare(store)
    with RestoreRecoveryReader.open(path, REPO) as reader:
        assert reader.inspect_operation(SPACE, KEY) == state
        assert reader.inspect_recovery_intent(SPACE, KEY, 4) is None
    assert unexpected.read_bytes() == b"unverified private entry"
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"ordinary", b"blocked")


def test_recovery_control_preserves_the_frozen_mode_zero_vector():
    vectors = importlib.import_module("native_qualification.operation_vectors")
    raw = codec.encode(vectors.vectors()[5])
    intent = RecoveryIntent.decode(raw)
    assert intent.encode() == raw
    assert intent.identity.raw.hex() == (
        "d9871d64e84093560809bcea028990d7c32ec5230acf9fac0360d00e67ac2acf"
    )


def test_recovery_can_enter_before_original_applying(tmp_path):
    for store, path, work, original, _, _, _ in prepared.make_operation(
        tmp_path, RestoreRecoveryStore
    ):
        staged = prepared.stage(store)
        prepared.prepare(store, staged)
        (work / "unexpected").write_bytes(b"preserve the new work")
        paused = store.cancel_restore(SPACE, key=KEY, expected_serial=1).operation
        assert paused.progress.action is OperationAction.CANCEL_PAUSE
        draft = prepare(store, 2)
        assert draft.intent.evidence == (draft.stage_digest,)
        admitted = begin(store, draft)
        with RestoreRecoveryReader.open(path, REPO) as reader:
            assert reader.inspect_recovery(SPACE, KEY).operation == admitted.operation
            assert reader.inspect_pair(SPACE, KEY, 0) is None
        assert admitted.operation.identity == original.identity
        with pytest.raises(StoreError, match="Stale"):
            store.begin_applying(
                SPACE,
                key=KEY,
                expected_serial=3,
                confirmation=RestoreConfirmation(
                    original.identity, staged.identity, staged.nonce
                ),
            )


def test_new_recovery_generation_is_refused_after_materialized(paused):
    store, path, _, _, _, _, _, _ = paused
    store.resume_applying(SPACE, key=KEY, expected_serial=4)
    for serial in range(5, 9):
        store.apply_next(SPACE, key=KEY, expected_serial=serial)
    materialized = store.materialize_restore(SPACE, key=KEY, expected_serial=9)
    assert materialized.proof is not None
    pause = store.cancel_restore(SPACE, key=KEY, expected_serial=10)
    assert pause.operation.progress.action is OperationAction.COMMIT_PAUSE
    with pytest.raises(StoreError, match="before Materialized"):
        prepare(store, 11)
    with RestoreRecoveryReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) == materialized
        assert reader.inspect_recovery_generation(SPACE, KEY, 1) is None
    assert store.resume_commit(SPACE, key=KEY, expected_serial=11).progress.phase is (
        OperationPhase.MATERIALIZED
    )


def test_sql_binds_confirmation_to_exact_intent_and_event(paused):
    store, path, _, _, state, _, _, _ = paused
    draft = prepare(store)
    confirmation = confirm(draft)
    op = state.identity.raw
    args = (
        op,
        1,
        5,
        4,
        draft.intent.identity.raw,
        draft.intent.nonce,
        confirmation.encode(REPO, SPACE),
    )
    with closing(prepared.plans.connect(path)) as db:
        for wrong in ((op, 2, *args[2:]), (*args[:5], b"x" * 16, args[-1])):
            with pytest.raises(sqlite3.IntegrityError, match="exact current intent"):
                db.execute(
                    "INSERT INTO restore_recovery_generation VALUES(?,?,?,?,?,?,?)",
                    wrong,
                )
        with pytest.raises(sqlite3.IntegrityError, match="predecessor and authority"):
            db.execute(
                "INSERT INTO restore_operation_event VALUES(?,5,'recover','recovery',NULL)",
                (op,),
            )
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT INTO restore_recovery_generation VALUES(?,?,?,?,?,?,?)", args
        )
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
        assert db.execute(
            "SELECT count(*) FROM restore_recovery_generation"
        ).fetchone() == (0,)
    begin(store, draft)
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        for statement in (
            "DELETE FROM restore_recovery_intent",
            "UPDATE restore_recovery_intent SET observed=zeroblob(32)",
            "DELETE FROM restore_recovery_generation",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(statement)


_WORKER = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_recovery_control import RecoveryConfirmation
from yeokcham.restore_recovery_store import RestoreRecoveryReader, RestoreRecoveryStore
path, cut = Path(sys.argv[1]), sys.argv[2]
repo, space, key = RepositoryId(b'r'*32), WorkspaceId(b'w'*16), b'original restore'
if cut != 'restore-recovery-draft-committed':
    with RestoreRecoveryReader.open(path, repo) as reader:
        intent = reader.inspect_recovery_intent(space, key, 4).intent
with RestoreRecoveryStore.open(path, repo) as store:
    def die(event):
        if event == cut:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    if cut == 'restore-recovery-draft-committed':
        store.prepare_recovery(space, key=key, expected_serial=4)
    else:
        confirmation = RecoveryConfirmation(intent.operation, intent.generation,
                                            intent.identity, intent.nonce)
        store.begin_recovery(space, key=key, expected_serial=4, confirmation=confirmation)
"""


@pytest.mark.parametrize(
    "cut",
    (
        "restore-recovery-draft-committed",
        "restore-recovery-before-commit",
        "journal-sync",
        "restore-recovery-committed",
    ),
)
def test_recovery_retries_interruptions_under_original_owner(
    paused, tmp_path, probe, cut
):
    store, path, work, stage, state, _, _, _ = paused
    (work / "user change").write_bytes(b"must stay")
    kept = stage / "0" / "original-link"
    inode = kept.lstat().st_ino
    draft = None if cut == "restore-recovery-draft-committed" else prepare(store)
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
            RestoreRecoveryReader.open(path, REPO)
    with RestoreRecoveryStore.open(path, REPO) as reopened:
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute(
                "SELECT operation FROM restore_active_owner"
            ).fetchall() == [(state.identity.raw,)]
            expected = int(cut == "restore-recovery-committed")
            assert db.execute(
                "SELECT count(*) FROM restore_recovery_generation"
            ).fetchone() == (expected,)
            assert db.execute(
                "SELECT count(*) FROM restore_operation_event WHERE action='recover'"
            ).fetchone() == (expected,)
        replayed = prepare(reopened)
        assert draft is None or replayed == draft
        last = begin(reopened, replayed)
        assert last.operation.progress.serial == 5
        assert begin(reopened, replayed) == last
    with RestoreRecoveryReader.open(path, REPO) as reader:
        assert reader.inspect_recovery_generation(SPACE, KEY, 1) == last
    assert (work / "user change").read_bytes() == b"must stay"
    assert kept.lstat().st_ino == inode
