"""Qualify the exact zero-action Recovery proof and historical replay."""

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
from yeokcham import codec, restore_recovery_native
from yeokcham.object_files import StoreError
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_apply_native import ApplySyncError, NativeApplication
from yeokcham.restore_keep_current_store import (
    RestoreKeepCurrentReader,
    RestoreKeepCurrentStore,
)
from yeokcham.restore_operation_progress import (
    OperationAction,
    OperationPhase,
    PauseReason,
)

REPO, SPACE, KEY = prepared.REPO, prepared.SPACE, prepared.KEY
probe = prepared.probe


@pytest.fixture
def paused(tmp_path):
    for store, path, work, original, _, _, _ in prepared.make_operation(
        tmp_path, RestoreKeepCurrentStore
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
        store.cancel_restore(SPACE, key=KEY, expected_serial=3)
        stage = prepared.generation(path, original)
        (work / "unexpected").write_bytes(b"keep this work")
        (stage / "0" / "new in retained directory").write_bytes(b"keep this too")
        yield store, path, work, stage, pair


@pytest.fixture
def confirmed(paused):
    store, _, _, _, _ = paused
    generation = recovery.begin(store, recovery.prepare(store))
    return (*paused, generation)


def keep(store, serial=5):
    return store.keep_current_files(SPACE, key=KEY, expected_serial=serial)


def test_cannot_record_result_until_the_exact_generation_is_confirmed(paused):
    store, path, _, _, _ = paused
    draft = recovery.prepare(store)
    with pytest.raises(StoreError, match="Stale"):
        keep(store, 4)
    with RestoreKeepCurrentReader.open(path, REPO) as reader:
        assert reader.inspect_recovery_generation(SPACE, KEY, 1) is None
        assert reader.inspect_materialized(SPACE, KEY) is None
    generation = recovery.begin(store, draft)
    assert keep(store).proof.state == generation.draft.intent.result


def test_records_fresh_zero_action_proof_and_preserves_all_live_and_retained_inodes(
    confirmed, monkeypatch
):
    store, path, work, stage, pair, generation = confirmed
    paths = (
        work / "convert",
        work / "unexpected",
        stage / "0",
        stage / "0" / "original-link",
    )
    before = [entry.lstat().st_ino for entry in paths]
    save = store.workspace(SPACE)
    with RestoreKeepCurrentReader.open(path, REPO) as reader:
        history = reader.history(SPACE)

    def unexpected_move(*args):
        pytest.fail("zero-action Recovery attempted a restore move")

    monkeypatch.setattr(NativeApplication, "_rename", unexpected_move)
    materialized = store.materialize_restore(SPACE, key=KEY, expected_serial=5)
    assert materialized.operation.progress.phase is OperationPhase.MATERIALIZED
    assert (
        materialized.operation.progress.action is OperationAction.RECOVERY_MATERIALIZE
    )
    assert materialized.operation.progress.serial == 6
    assert materialized.operation.identity == generation.operation.identity
    proof = materialized.proof
    assert proof.state == generation.draft.intent.result
    assert proof.retained_state == generation.draft.stage_state
    assert (proof.first_serial, proof.last_serial, proof.pair_digests) == (5, 5, ())
    wire = codec.decode(proof.wire)
    assert wire[:8] == [
        4,
        1,
        generation.operation.identity.raw,
        1,
        generation.confirmation.intent.raw,
        5,
        5,
        proof.state.raw,
    ]
    assert wire[-1] == []
    assert [entry.lstat().st_ino for entry in paths] == before
    assert (work / "unexpected").read_bytes() == b"keep this work"
    assert (stage / "0" / "new in retained directory").read_bytes() == b"keep this too"
    assert store.workspace(SPACE) == save
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM restore_applied_pair").fetchone() == (
            1,
        )
        assert db.execute("SELECT count(*) FROM restore_materialized").fetchone() == (
            0,
        )
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == [
            (generation.operation.identity.raw,)
        ]
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"new", b"blocked")
    with pytest.raises(StoreError, match="Stale"):
        store.commit_restore(SPACE, key=KEY, expected_serial=6)
    with RestoreKeepCurrentReader.open(path, REPO) as reader:
        assert reader.history(SPACE) == history
        assert reader.inspect_materialized(SPACE, KEY) == materialized
        assert reader.verify_materialized(SPACE, KEY) == materialized
        assert reader.inspect_pair(SPACE, KEY, 0) == pair
        assert reader.inspect_application(SPACE, KEY).classification is None
        assert reader.inspect_committed(SPACE, KEY) is None

    (work / "unexpected").write_bytes(b"later private edit")
    assert keep(store) == materialized
    assert store.materialize_restore(SPACE, key=KEY, expected_serial=5) == materialized
    with pytest.raises(StoreError, match="Stale"):
        keep(store, 6)
    with RestoreKeepCurrentReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) == materialized
        with pytest.raises(StoreError, match="Stale"):
            reader.verify_materialized(SPACE, KEY)
    assert (work / "unexpected").read_bytes() == b"later private edit"


@pytest.mark.parametrize("side", ["live", "retained"])
def test_change_after_sync_pauses_and_requires_a_new_exact_confirmation(
    confirmed, monkeypatch, side
):
    store, path, work, stage, _, generation = confirmed
    entry = (work if side == "live" else stage / "0") / "later"

    def external_change(event):
        if event == "restore-keep-current-synced":
            entry.write_bytes(b"late work stays")

    with monkeypatch.context() as scope:
        scope.setattr(store._metadata, "_event", external_change)
        paused = keep(store)
    assert paused.proof is None
    assert (
        paused.operation.progress.action is OperationAction.RECOVERY_MATERIALIZE_PAUSE
    )
    assert paused.operation.progress.reason is (
        PauseReason.TARGET_UNVERIFIED
        if side == "live"
        else PauseReason.RETENTION_UNVERIFIED
    )
    with RestoreKeepCurrentReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) is None
        assert (
            reader.inspect_recovery(SPACE, KEY).blocker
            is paused.operation.progress.reason
        )
    with pytest.raises(StoreError, match="Stale"):
        store.resume_keep_current(SPACE, key=KEY, expected_serial=6)
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"blocked", b"still paused")
    draft = recovery.prepare(store, 6)
    assert draft.intent.generation == 2
    assert generation.confirmation.intent.raw in draft.intent.evidence
    recovery.begin(store, draft)
    result = keep(store, 7)
    assert codec.decode(result.proof.wire)[3] == 2
    assert keep(store) == paused
    assert entry.read_bytes() == b"late work stays"


def test_sync_failure_stays_paused_until_the_same_generation_is_requalified(
    confirmed, monkeypatch
):
    store, path, _, _, _, generation = confirmed

    def fail(_):
        raise ApplySyncError(
            OSError(errno.EIO, "simulated retained directory sync failure")
        )

    with monkeypatch.context() as scope:
        scope.setattr(restore_recovery_native, "_fsync", fail)
        pause = keep(store)
    assert pause.proof is None
    assert pause.operation.progress.reason is PauseReason.DURABILITY_UNVERIFIED
    with RestoreKeepCurrentReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) is None
    resumed = store.resume_keep_current(SPACE, key=KEY, expected_serial=6)
    assert resumed.progress.phase is OperationPhase.RECOVERY
    result = keep(store, 7)
    assert result.proof.state == generation.draft.intent.result
    assert (result.proof.first_serial, result.proof.last_serial) == (7, 7)
    assert store.resume_keep_current(SPACE, key=KEY, expected_serial=6) == resumed
    assert keep(store) == pause


def test_keep_current_does_not_require_an_original_apply_receipt(tmp_path):
    for store, path, work, original, _, _, _ in prepared.make_operation(
        tmp_path, RestoreKeepCurrentStore
    ):
        staged = prepared.stage(store)
        prepared.prepare(store, staged)
        (work / "new").write_bytes(b"later files")
        assert store.cancel_restore(SPACE, key=KEY, expected_serial=1).receipt is None
        recovery.begin(store, recovery.prepare(store, 2))
        result = keep(store, 3)
        assert result.operation.identity == original.identity
        assert result.proof.pair_digests == ()
        with RestoreKeepCurrentReader.open(path, REPO) as reader:
            assert reader.inspect_materialized(SPACE, KEY) == result
            assert reader.inspect_recovery(SPACE, KEY).operation == result.operation
            assert reader.inspect_application(SPACE, KEY) is None


def test_sql_requires_matching_confirmed_generation_state_and_terminal_event(confirmed):
    store, path, _, _, _, generation = confirmed
    draft = generation.draft
    op = generation.operation.identity.raw
    args = (
        op,
        1,
        6,
        draft.intent.identity.raw,
        draft.intent.result.raw,
        draft.stage_state.raw,
        draft.observation.raw,
        b"p" * 32,
        b"proof placeholder",
    )
    insert = "INSERT INTO restore_keep_current VALUES(?,?,?,?,?,?,?,?,?)"
    with closing(prepared.plans.connect(path)) as db:
        for wrong in (
            (op, 2, *args[2:]),
            (*args[:3], b"wrong intent", *args[4:]),
            (*args[:4], draft.intent.safety.raw, *args[5:]),
            (*args[:5], b"x" * 32, *args[6:]),
        ):
            with pytest.raises(
                sqlite3.IntegrityError, match="exact confirmed Recovery State"
            ):
                db.execute(insert, wrong)
        with pytest.raises(sqlite3.IntegrityError, match="predecessor and authority"):
            db.execute(
                """INSERT INTO restore_operation_event VALUES
                   (?,6,'recovery-materialize','materialized',NULL)""",
                (op,),
            )
        db.execute("BEGIN IMMEDIATE")
        db.execute(insert, args)
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
        assert db.execute("SELECT count(*) FROM restore_keep_current").fetchone() == (
            0,
        )
    assert keep(store).proof is not None
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute(
            "SELECT count(*) FROM restore_operation_root WHERE role='keep-current-observation'"
        ).fetchone() == (1,)
        for sql in (
            "DELETE FROM restore_keep_current",
            "UPDATE restore_keep_current SET state=zeroblob(32)",
            """INSERT INTO restore_operation_event VALUES
               (?,7,'commit-pause','paused','space-changed')""",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql, (op,) if "?" in sql else ())


_WORKER = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_keep_current_store import RestoreKeepCurrentStore
path, cut = Path(sys.argv[1]), sys.argv[2]
with RestoreKeepCurrentStore.open(path, RepositoryId(b'r'*32)) as store:
    def die(event):
        if event == cut:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    store.keep_current_files(WorkspaceId(b'w'*16), key=b'original restore', expected_serial=5)
"""


@pytest.mark.parametrize(
    "cut",
    (
        "restore-keep-current-before-commit",
        "journal-sync",
        "restore-keep-current-committed",
    ),
)
def test_interrupted_keep_current_replays_the_exact_proof(
    confirmed, tmp_path, probe, cut
):
    store, path, work, stage, _, generation = confirmed
    kept = stage / "0" / "original-link"
    inode = kept.lstat().st_ino
    state = store.workspace(SPACE)
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "keep-current.so"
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
            RestoreKeepCurrentReader.open(path, REPO)
    with RestoreKeepCurrentStore.open(path, REPO) as reopened:
        published = int(cut == "restore-keep-current-committed")
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute(
                "SELECT count(*) FROM restore_keep_current"
            ).fetchone() == (published,)
            assert db.execute(
                "SELECT count(*) FROM restore_operation_event WHERE action='recovery-materialize'"
            ).fetchone() == (published,)
            assert db.execute(
                "SELECT operation FROM restore_active_owner"
            ).fetchall() == [(generation.operation.identity.raw,)]
        assert reopened.workspace(SPACE) == state
        result = keep(reopened)
        assert result.proof.state == generation.draft.intent.result
        assert keep(reopened) == result
    with RestoreKeepCurrentReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) == result
    assert kept.lstat().st_ino == inode
    assert (work / "unexpected").read_bytes() == b"keep this work"
