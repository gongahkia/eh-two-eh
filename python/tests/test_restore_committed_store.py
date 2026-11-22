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
from yeokcham.attachment_control import AttachmentToken
from yeokcham.errors import Code, ContentError
from yeokcham.object_files import StoreError
from yeokcham.private_store import MAX_SEQUENCE
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_committed_store import (
    RestoreCommittedReader,
    RestoreCommittedStore,
)
from yeokcham.restore_operation_progress import OperationPhase

REPO, SPACE, KEY, CHECKPOINT = (
    prepared.REPO,
    prepared.SPACE,
    prepared.KEY,
    prepared.CHECKPOINT,
)
probe = prepared.probe


@pytest.fixture
def operation(tmp_path):
    for (
        store,
        path,
        work,
        original,
        expected,
        retained,
        baseline,
    ) in prepared.make_operation(
        tmp_path,
        RestoreCommittedStore,
    ):
        ordinary = prepared.plans.save(store, b"saved baseline", KEY)
        assert ordinary.capture == baseline.capture and not ordinary.changed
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
        yield store, path, work, original, expected, retained, proof


def commit(store, serial=8):
    return store.commit_restore(SPACE, key=KEY, expected_serial=serial)


def test_publishes_reserved_safety_save_and_selects_exact_target(operation):
    store, path, work, original, expected, retained, ready = operation
    allocated = store.workspace(SPACE).next_sequence
    stage = prepared.generation(path, original)
    kept_inode = (stage / "2").stat().st_ino
    (work / "f").write_bytes(b"later private edit")

    switched = commit(store)
    assert switched.operation.progress.phase is OperationPhase.COMMITTED
    assert switched.operation.progress.serial == 9
    receipt = switched.receipt
    assert receipt.label == "Switched"
    assert receipt.target.identity == original.plan.intent.target
    assert receipt.target.snapshot == retained.target
    assert receipt.safety.identity.sequence == expected.next_sequence
    assert receipt.safety.parent == expected.cursor
    assert receipt.safety.snapshot == retained.working
    assert receipt.version == expected.version + 1
    state = store.workspace(SPACE)
    assert state.cursor == receipt.target.identity and state.version == receipt.version
    assert state.next_sequence == allocated

    with RestoreCommittedReader.open(path, REPO) as reader:
        assert reader.inspect_committed(SPACE, KEY) == switched
        assert reader.inspect_materialized(SPACE, KEY) == ready
        assert reader.inspect_operation(SPACE, KEY) == switched.operation
        history = reader.history(SPACE)
        assert len(history) == 3
        assert history[0] == receipt.target and history[-1] == receipt.safety
        safety = reader.read_snapshot(receipt.safety.identity, max_file_bytes=100)
        assert safety[b"f",].data == b"unsaved"
        assert safety[b"remove", b"only-copy"].data == b"precious"
        ordinary = reader.inspect_request(SPACE, KEY)
        assert ordinary.result.capture == expected.cursor
    assert materialized.materialize(store) == ready
    assert commit(store) == switched
    with pytest.raises(StoreError, match="Stale"):
        commit(store, 9)
    assert (work / "f").read_bytes() == b"later private edit"
    assert (stage / "2").stat().st_ino == kept_inode
    assert (stage / "2").read_bytes() == b"unsaved"


def test_selects_an_existing_equal_state_save_without_a_new_safety_save(tmp_path):
    path, live, stage = (tmp_path / name for name in ("store", "live", "provision"))
    live.mkdir(mode=0o700)
    stage.mkdir(mode=0o700)
    with RestoreCommittedStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        attachment = store.attach(
            SPACE,
            parent=live,
            staging=stage,
            leaf=b"report",
            key=b"attach",
            token=AttachmentToken(b"t" * 16),
        )
        target = prepared.plans.save(store, b"same bytes", b"earliest")
        prepared.plans.save(store, b"different bytes", b"middle")
        source = prepared.plans.save(store, b"same bytes", b"latest")
        assert source.snapshot == target.snapshot and source.capture != target.capture
        (live / "report" / "f").write_bytes(b"same bytes")
        preimage = store.workspace(SPACE)
        store.record_plan(
            expected=preimage,
            attachment=attachment,
            target=target.capture,
            target_state=target.snapshot,
            key=KEY,
        )
        op = store.start_operation(SPACE, key=KEY)
        store.retain_state(SPACE, key=KEY, capture_key=CHECKPOINT, expected_serial=0)
        staged = prepared.stage(store)
        assert staged.actions == ()
        assert prepared.prepare(store, staged).reserved_sequence is None
        store.begin_applying(
            SPACE,
            key=KEY,
            expected_serial=1,
            confirmation=RestoreConfirmation(
                op.identity, staged.identity, staged.nonce
            ),
        )
        with pytest.raises(StoreError, match="Materialized"):
            commit(store, 2)
        materialized.materialize(store, 2)
        receipt = commit(store, 3).receipt
        assert receipt.target.identity == target.capture
        assert receipt.safety is None
        assert store.workspace(SPACE).cursor == target.capture
        assert store.workspace(SPACE).next_sequence == preimage.next_sequence
        assert store.workspace(SPACE).version == preimage.version + 1
    with RestoreCommittedReader.open(path, REPO) as reader:
        assert len(reader.history(SPACE)) == 3
        assert reader.inspect_committed(SPACE, KEY).receipt == receipt


def test_missing_retained_evidence_pauses_publication_and_resumes_under_original_key(
    operation,
):
    store, path, work, original, expected, _, ready = operation
    member = path / "objects" / ready.proof.retained_state.hex()
    backup = path.parent / "kept-retained-root"
    member.rename(backup)
    preimage = store.workspace(SPACE)
    paused = commit(store)
    assert paused.operation.progress.reason == "evidence-unavailable"
    assert paused.receipt is None
    assert store.workspace(SPACE) == preimage
    with RestoreCommittedReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) == ready
        assert reader.inspect_committed(SPACE, KEY) is None
        assert (
            reader.inspect_recovery(SPACE, KEY).blocker
            == paused.operation.progress.reason
        )
        assert len(reader.history(SPACE)) == 2
    with pytest.raises(ContentError) as refusal:
        store.resume_commit(SPACE, key=KEY, expected_serial=9)
    assert refusal.value.code is Code.UNAVAILABLE
    backup.rename(member)
    resumed = store.resume_commit(SPACE, key=KEY, expected_serial=9)
    assert resumed.progress.phase is OperationPhase.MATERIALIZED
    assert resumed.progress.serial == 10
    (work / "later").write_bytes(b"preserve this")
    switched = commit(store, 10)
    assert switched.operation.progress.serial == 11
    assert switched.receipt.safety.identity.sequence == expected.next_sequence
    assert commit(store, 10) == switched
    assert commit(store) == paused
    assert store.resume_commit(SPACE, key=KEY, expected_serial=9) == resumed
    assert materialized.materialize(store) == ready
    assert (work / "later").read_bytes() == b"preserve this"
    assert (prepared.generation(path, original) / "2").read_bytes() == b"unsaved"


def test_sql_requires_exact_owner_and_atomic_result_history_and_event(operation):
    store, path, _, original, expected, retained, ready = operation
    op, target = original.identity.raw, original.plan.intent.target
    args = (
        op,
        9,
        ready.proof.digest,
        SPACE.raw,
        KEY,
        target.sequence,
        retained.target.raw,
        expected.next_sequence,
        expected.version + 1,
    )
    with closing(prepared.plans.connect(path)) as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "UPDATE space SET cursor=?,version=version+1 WHERE id=?",
                (target.sequence, SPACE.raw),
            )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO restore_operation_event VALUES(?,9,'commit','committed',NULL)",
                (op,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO save(space,seq,parent,snapshot,restore_operation) VALUES(?,?,?,?,?)",
                (
                    SPACE.raw,
                    expected.next_sequence,
                    expected.cursor.sequence,
                    retained.working.raw,
                    op,
                ),
            )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO restore_committed VALUES(?,?,?,?,?,?,?,?,?)",
                (*args[:-2], None, args[-1]),
            )
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO restore_committed VALUES(?,?,?,?,?,?,?,?,?)", args)
        assert db.execute("SELECT count(*) FROM save").fetchone() == (3,)
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
        assert db.execute("SELECT count(*) FROM save").fetchone() == (2,)
        assert db.execute("SELECT count(*) FROM restore_committed").fetchone() == (0,)
        assert db.execute(
            "SELECT cursor,version FROM space WHERE id=?", (SPACE.raw,)
        ).fetchone() == (
            expected.cursor.sequence,
            expected.version,
        )
    assert commit(store).receipt is not None
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        for sql in (
            "DELETE FROM restore_committed",
            "UPDATE restore_committed SET safety_seq=NULL",
            "UPDATE save SET restore_operation=NULL WHERE restore_operation IS NOT NULL",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql)


def set_space_counter(path, column, value):
    # seed an otherwise impractical counter boundary in the disposable fixture
    assert column in ("next_seq", "version")
    with closing(prepared.plans.connect(path)) as db:
        trigger = db.execute(
            "SELECT sql FROM sqlite_schema WHERE name='space_advance'"
        ).fetchone()[0]
        db.execute("BEGIN IMMEDIATE")
        db.execute("DROP TRIGGER space_advance")
        db.execute(f"UPDATE space SET {column}=? WHERE id=?", (value, SPACE.raw))
        db.execute(trigger)
        db.execute("COMMIT")


def test_stale_space_version_pauses_without_publishing_a_safety_save(operation):
    store, path, _, _, expected, _, ready = operation
    set_space_counter(path, "version", expected.version + 1)
    paused = commit(store)
    assert paused.operation.progress.reason == "space-changed"
    assert paused.receipt is None
    with RestoreCommittedReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) == ready
        assert reader.inspect_committed(SPACE, KEY) is None
        assert len(reader.history(SPACE)) == 2
        assert reader.workspace(SPACE).cursor == expected.cursor


def test_last_reserved_sequence_is_published_with_an_exhausted_allocator(tmp_path):
    path, live, stage = (tmp_path / name for name in ("store", "live", "provision"))
    live.mkdir(mode=0o700)
    stage.mkdir(mode=0o700)
    with RestoreCommittedStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        attachment = store.attach(
            SPACE,
            parent=live,
            staging=stage,
            leaf=b"report",
            key=b"attach",
            token=AttachmentToken(b"t" * 16),
        )
        target = prepared.plans.save(store, b"selected", b"selected")
        work = live / "report"
        (work / "f").write_bytes(b"pending work")
        set_space_counter(path, "next_seq", MAX_SEQUENCE - 1)
        preimage = store.workspace(SPACE)
        store.record_plan(
            expected=preimage,
            attachment=attachment,
            target=target.capture,
            target_state=target.snapshot,
            key=KEY,
        )
        op = store.start_operation(SPACE, key=KEY)
        store.retain_state(SPACE, key=KEY, capture_key=CHECKPOINT, expected_serial=0)
        staged = prepared.stage(store)
        assert prepared.prepare(store, staged).reserved_sequence == MAX_SEQUENCE - 1
        assert store.workspace(SPACE).next_sequence is None
        store.begin_applying(
            SPACE,
            key=KEY,
            expected_serial=1,
            confirmation=RestoreConfirmation(
                op.identity, staged.identity, staged.nonce
            ),
        )
        store.apply_next(SPACE, key=KEY, expected_serial=2)
        materialized.materialize(store, 3)
        result = commit(store, 4).receipt
        assert result.target.identity == target.capture
        assert result.safety.identity.sequence == MAX_SEQUENCE - 1
        assert store.workspace(SPACE).next_sequence is None
        assert store.workspace(SPACE).version == preimage.version + 1
    with RestoreCommittedReader.open(path, REPO) as reader:
        assert reader.verify_materialized(SPACE, KEY).proof.state == target.snapshot
        assert reader.history(SPACE)[-1] == result.safety


@pytest.mark.parametrize(
    "cut", ["restore-commit-before-commit", "journal-sync", "restore-commit-committed"]
)
def test_interruption_resolves_the_original_key_as_one_switch(
    operation, tmp_path, probe, cut
):
    store, path, work, original, expected, _, _ = operation
    allocated = store.workspace(SPACE).next_sequence
    stage = prepared.generation(path, original)
    inode = (stage / "2").stat().st_ino
    worker = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_committed_store import RestoreCommittedStore
with RestoreCommittedStore.open(Path(sys.argv[1]), RepositoryId(b'r'*32)) as store:
    def die(event):
        if event == sys.argv[2]:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    store.commit_restore(WorkspaceId(b'w'*16), key=b'original restore', expected_serial=8)
"""
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "commit.so"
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
            RestoreCommittedReader.open(path, REPO)
    (work / "after-death").write_bytes(b"later working data")
    with RestoreCommittedStore.open(path, REPO) as reopened:
        published = cut == "restore-commit-committed"
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute("SELECT count(*) FROM restore_committed").fetchone() == (
                int(published),
            )
            assert db.execute(
                "SELECT count(*) FROM save WHERE restore_operation IS NOT NULL"
            ).fetchone() == (int(published),)
        recovered_state = reopened.workspace(SPACE)
        assert recovered_state.cursor == (
            original.plan.intent.target if published else expected.cursor
        )
        assert recovered_state.version == expected.version + int(published)
        assert recovered_state.next_sequence == allocated
        switched = commit(reopened)
        assert switched.receipt is not None
        assert switched.receipt.safety.identity.sequence == expected.next_sequence
        assert commit(reopened) == switched
    with RestoreCommittedReader.open(path, REPO) as reader:
        assert reader.inspect_committed(SPACE, KEY) == switched
        assert len(reader.history(SPACE)) == 3
        assert reader.workspace(SPACE).cursor == original.plan.intent.target
    assert (stage / "2").stat().st_ino == inode
    assert (stage / "2").read_bytes() == b"unsaved"
    assert (work / "after-death").read_bytes() == b"later working data"
