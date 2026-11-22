"""Qualify two-stage Safety retention, atomic release and original-serial replay."""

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
import test_restore_prepared_store as prepared
import test_restore_recovery_store as recovery
import test_restore_safety_action_store as first
import test_restore_safety_moves_store as moves
import test_restore_safety_store as safety
import test_restore_safety_switched_store as switched
from yeokcham import codec
from yeokcham.attachment_control import AttachmentClaimId, AttachmentSealId
from yeokcham.attachment_writer import AttachmentReceipt
from yeokcham.errors import ContentError
from yeokcham.identities import ContentId
from yeokcham.object_files import StoreError
from yeokcham.restore_operation_progress import OperationAction, OperationPhase
from yeokcham.restore_recovery_native import stage_digest
from yeokcham.restore_recovery_store import _read_evidence
from yeokcham.restore_safety_done_native import numbered_digest
from yeokcham.restore_safety_done_store import (
    RestoreSafetyDoneReader,
    RestoreSafetyDoneStore,
)

REPO, SPACE, KEY = first.REPO, first.SPACE, first.KEY
probe = prepared.probe


@pytest.fixture
def ready(tmp_path):
    yield from first.make_ready(
        tmp_path, writer=RestoreSafetyDoneStore, edit=moves.prepare_multiple
    )


@pytest.fixture
def published(ready):
    store, path, work, earlier, ready = ready
    proof = switched.finish_moves(store, ready)
    result = switched.switch(store, proof.operation.progress.serial)
    return store, path, work, earlier, ready, proof, result


def complete(store, serial=12, key=KEY):
    return store.complete_restore(SPACE, key=key, expected_serial=serial)


def test_done_records_both_stages_releases_space_and_replays_after_a_new_restore(
    published,
):
    store, path, work, earlier, ready, materialized, switched_result = published
    numbered = earlier.with_name("1")
    nodes = (
        numbered / "0",
        numbered / "1",
        numbered / "3",
        earlier / "0" / "original-link",
    )
    identities = tuple(node.lstat().st_ino for node in nodes)
    before = store.workspace(SPACE)
    op = ready.operation.identity
    with closing(prepared.plans.connect(path)) as db:
        old_pins = set(
            db.execute(
                "SELECT role,root FROM restore_operation_root WHERE operation=?",
                (op.raw,),
            )
        )
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"blocked", b"before Done")
    with pytest.raises(StoreError):
        complete(store, key=b"another key")
    with pytest.raises(StoreError):
        complete(store, 11)
    done = complete(store)
    assert done.operation.progress.projection() == (
        13,
        "recovery-safety-complete",
        "completed",
        None,
    )
    assert done.receipt.label == "Done"
    assert done.receipt.switched == switched_result.receipt
    assert done.receipt.generation == ready.plan.stage
    assert done.receipt.retained_state == materialized.proof.retained_state
    assert done.receipt.earlier_retained_state == ready.plan.draft.stage_state
    assert store.workspace(SPACE) == before
    assert tuple(node.lstat().st_ino for node in nodes) == identities
    with closing(prepared.plans.connect(path)) as db:
        row = db.execute(
            """SELECT numbered_evidence,numbered_digest,earlier_evidence,earlier_digest
               FROM restore_safety_completed WHERE operation=?""",
            (op.raw,),
        ).fetchone()
        pins = set(
            db.execute(
                "SELECT role,root FROM restore_completed_pin WHERE operation=?",
                (op.raw,),
            )
        )
        assert pins == old_pins | {
            ("safety-done-numbered-evidence", row[0]),
            ("safety-done-earlier-evidence", row[2]),
        }
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == []
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    with RestoreSafetyDoneReader.open(path, REPO) as reader:
        assert reader.inspect_completed(SPACE, KEY) == done
        assert reader.inspect_committed(SPACE, KEY) == switched_result
        assert reader.verify_materialized(SPACE, KEY) == materialized
        stage = _read_evidence(reader._metadata, ContentId(row[0]))
        earlier_evidence = _read_evidence(reader._metadata, ContentId(row[2]))
        assert (
            numbered_digest(stage) == row[1]
            and stage_digest(earlier_evidence) == row[3]
        )
        assert codec.decode(stage)[1:5] == [
            op.raw,
            1,
            ready.plan.stage.value(),
            done.receipt.retained_state.raw,
        ]
        assert [item[0] for item in codec.decode(stage)[6]] == [b"0", b"1", b"3"]
        assert codec.decode(earlier_evidence)[3:5] == [
            done.receipt.earlier_stage.value(),
            done.receipt.earlier_retained_state.raw,
        ]
    with pytest.raises(StoreError, match="retention is closed"):
        store.retain_state(SPACE, key=KEY, capture_key=b"late", expected_serial=13)
    saved = prepared.plans.save(store, b"later private work", b"released")
    with RestoreSafetyDoneReader.open(path, REPO) as reader:
        assert (
            reader.history(SPACE)[-1].parent == switched_result.receipt.target.identity
        )
    assert store.workspace(SPACE).cursor == saved.capture
    new_key = b"another restore after release"
    original = ready.operation.plan.intent
    target = switched_result.receipt.target
    store.record_plan(
        expected=store.workspace(SPACE),
        attachment=AttachmentReceipt(
            AttachmentClaimId(original.attachment_claim),
            AttachmentSealId(original.attachment_seal),
        ),
        target=target.identity,
        target_state=target.snapshot,
        key=new_key,
    )
    next_op = store.start_operation(SPACE, key=new_key)
    store.retain_state(
        SPACE, key=new_key, capture_key=prepared.CHECKPOINT, expected_serial=0
    )
    staged = store.stage_restore(
        SPACE, key=new_key, capture_key=prepared.CHECKPOINT, expected_serial=0
    )
    store.prepare_restore(SPACE, key=new_key, plan=staged.identity, expected_serial=0)
    (work / "later").write_bytes(b"later edit")
    assert complete(store) == done
    assert switched.switch(store) == switched_result
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == [
            (next_op.identity.raw,)
        ]


def test_done_is_independent_of_later_live_edits_and_moved_live_root(published):
    store, _, work, earlier, _, _, switched_result = published
    moved = work.with_name("moved live root")
    work.rename(moved)
    work.mkdir()
    (work / "foreign").write_bytes(b"replacement tree")
    (moved / "f").write_bytes(b"work done after Switched")
    assert complete(store).receipt.switched == switched_result.receipt
    assert (work / "foreign").read_bytes() == b"replacement tree"
    assert (moved / "f").read_bytes() == b"work done after Switched"
    assert (earlier / "0" / "original-link").is_symlink()


@pytest.mark.parametrize("changed", ("numbered", "earlier"))
def test_same_bytes_substitution_pauses_until_original_returns(published, changed):
    store, path, _, earlier, _, _, switched_result = published
    original = (
        (earlier.with_name("1") / "0")
        if changed == "numbered"
        else (earlier / "0" / "original-link")
    )
    inode = original.lstat().st_ino
    parked = earlier.parent / "actual original"
    original.rename(parked)
    if changed == "numbered":
        original.write_bytes(parked.read_bytes())
    else:
        original.symlink_to(parked.readlink())
    paused = complete(store)
    assert (
        paused.receipt is None
        and paused.operation.progress.reason.value == "retention-unverified"
    )
    assert paused.operation.progress.serial == 13
    with pytest.raises(StoreError):
        store.resume_completion(SPACE, key=KEY, expected_serial=13)
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"still locked", b"blocked")
    with RestoreSafetyDoneReader.open(path, REPO) as reader:
        assert reader.inspect_completed(SPACE, KEY) is None
    foreign = earlier.parent / "replacement preserved"
    original.rename(foreign)
    parked.rename(original)
    resumed = store.resume_completion(SPACE, key=KEY, expected_serial=13)
    assert resumed.progress.action is OperationAction.RECOVERY_SAFETY_COMPLETE_RESUME
    result = complete(store, 14)
    assert result.receipt.switched == switched_result.receipt
    assert original.lstat().st_ino == inode and foreign.lstat().st_ino != inode
    assert complete(store) == paused
    assert store.resume_completion(SPACE, key=KEY, expected_serial=13) == resumed
    assert complete(store, 14) == result


def test_done_accepts_empty_numbered_stage(tmp_path, probe):
    for store, path, work, _, _, _, _ in prepared.make_operation(
        tmp_path, RestoreSafetyDoneStore
    ):
        prepared.prepare(store, prepared.stage(store))
        temporary = work / "temporary"
        temporary.write_bytes(b"force a pause")
        store.cancel_restore(SPACE, key=KEY, expected_serial=1)
        temporary.unlink()
        plan = safety.prepare(store, 2)
        assert not plan.intent.actions
        recovery.begin(store, plan.draft)
        ready = store.publish_safety_stage(SPACE, key=KEY, expected_serial=3)
        verified = switched.finish_moves(store, ready)
        outcome = switched.switch(store, verified.operation.progress.serial)
        done = complete(store, outcome.operation.progress.serial)
        assert done.operation.progress.phase is OperationPhase.COMPLETED
        with RestoreSafetyDoneReader.open(path, REPO) as reader:
            assert (
                reader._metadata._tree(done.receipt.retained_state, max_file_bytes=0)
                == {}
            )
            assert reader.inspect_completed(SPACE, KEY) == done


@pytest.mark.parametrize("stage", ("numbered", "earlier"))
def test_changes_after_both_syncs_pause_without_releasing(
    published, monkeypatch, stage
):
    store, path, _, earlier, _, _, _ = published
    member = (
        earlier.with_name("1") / "0"
        if stage == "numbered"
        else earlier / "keep earlier original directory" / "only-copy"
    )

    def change(event):
        if event == "restore-safety-retention-synced":
            member.write_bytes(b"later edits to retained data")

    monkeypatch.setattr(store._metadata, "_event", change)
    paused = complete(store)
    assert paused.receipt is None
    assert paused.operation.progress.reason.value == "retention-unverified"
    assert member.read_bytes() == b"later edits to retained data"
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM restore_active_owner").fetchone() == (
            1,
        )
        assert db.execute(
            "SELECT count(*) FROM restore_safety_completed"
        ).fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM restore_completed_pin").fetchone() == (
            0,
        )


@pytest.mark.parametrize("stage", ("numbered", "earlier"))
def test_failed_original_sync_pauses_and_can_resume(published, monkeypatch, stage):
    store, _, _, earlier, _, _, result = published
    member = (
        earlier.with_name("1") / "1"
        if stage == "numbered"
        else earlier / "keep earlier original directory" / "only-copy"
    )
    inode = member.stat().st_ino
    sync = os.fsync

    def fail(fd):
        if os.readlink(f"/proc/self/fd/{fd}") == str(member):
            raise OSError(errno.EIO, "fixture retained original fsync failure")
        return sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail)
        paused = complete(store)
    assert (
        paused.receipt is None
        and paused.operation.progress.reason.value == "durability-unverified"
    )
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"still locked", b"ordinary")
    resumed = store.resume_completion(SPACE, key=KEY, expected_serial=13)
    assert complete(store, resumed.progress.serial).receipt.switched == result.receipt
    assert member.stat().st_ino == inode


def test_done_pauses_if_switched_space_version_changed(published):
    store, path, _, _, _, _, _ = published
    expected = store.workspace(SPACE)
    committed.set_space_counter(path, "version", expected.version + 1)
    paused = complete(store)
    assert (
        paused.receipt is None
        and paused.operation.progress.reason.value == "space-changed"
    )
    with pytest.raises(StoreError, match="Switched Space changed"):
        store.resume_completion(SPACE, key=KEY, expected_serial=13)
    committed.set_space_counter(path, "version", expected.version)
    resume = store.resume_completion(SPACE, key=KEY, expected_serial=13)
    assert (
        complete(store, resume.progress.serial).operation.progress.phase
        is OperationPhase.COMPLETED
    )
    assert store.workspace(SPACE) == expected


def test_done_verifies_pins_from_an_abandoned_recovery(ready):
    store, path, work, _, abandoned = ready
    store.pause_recovery(SPACE, key=KEY, expected_serial=6)
    (work / "unexpected").write_bytes(b"new work after abandoned generation")
    plan = safety.prepare(store, 7)
    recovery.begin(store, plan.draft)
    published = store.publish_safety_stage(SPACE, key=KEY, expected_serial=8)
    proof = switched.finish_moves(store, published)
    result = switched.switch(store, proof.operation.progress.serial)
    serial = result.operation.progress.serial
    missing = path / "objects" / abandoned.plan.staged_evidence.hex()
    backup = path.parent / "missing pin evidence held aside"
    missing.rename(backup)
    paused = complete(store, serial)
    assert (
        paused.receipt is None
        and paused.operation.progress.reason.value == "evidence-unavailable"
    )
    with pytest.raises(ContentError):
        store.resume_completion(SPACE, key=KEY, expected_serial=serial + 1)
    backup.rename(missing)
    resumed = store.resume_completion(SPACE, key=KEY, expected_serial=serial + 1)
    assert complete(store, resumed.progress.serial).receipt.switched == result.receipt
    with closing(prepared.plans.connect(path)) as db:
        assert (
            "safety-stage-evidence",
            abandoned.plan.staged_evidence.raw,
        ) in db.execute(
            "SELECT role,root FROM restore_completed_pin WHERE operation=?",
            (result.operation.identity.raw,),
        ).fetchall()


def test_sql_requires_both_stage_bindings_and_terminal_event(published):
    store, path, _, _, ready, proof, result = published
    op = result.operation.identity.raw
    draft = ready.plan.draft
    event = "INSERT INTO restore_operation_event VALUES(?,13,'recovery-safety-complete','completed',NULL)"
    insert = "INSERT INTO restore_safety_completed VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
    with closing(prepared.plans.connect(path)) as db:
        numbered, earlier, prior = db.execute(
            """SELECT r.native,s.generation,(SELECT stage_digest FROM restore_safety_pair
                      WHERE operation=r.operation AND generation=r.generation ORDER BY ordinal DESC LIMIT 1)
               FROM restore_safety_ready r JOIN restore_staged s USING(operation)"""
        ).fetchone()
        exact = (
            op,
            1,
            13,
            12,
            numbered,
            proof.proof.retained_state.raw,
            prior,
            earlier,
            draft.stage_state.raw,
            draft.stage_digest,
            b"N" * 32,
            b"n" * 32,
            b"E" * 32,
            b"e" * 32,
        )
        with pytest.raises(sqlite3.IntegrityError, match="exact predecessor"):
            db.execute(event, (op,))
        for change in (3, 4, 5, 6, 7, 8, 9):
            bad = list(exact)
            bad[change] = 11 if change == 3 else b"x" * 32
            with pytest.raises(sqlite3.IntegrityError, match="both retained stages"):
                db.execute(insert, bad)
        db.execute("BEGIN IMMEDIATE")
        db.execute(insert, exact)
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == [
            (op,)
        ]
        assert not db.execute("SELECT * FROM restore_completed_pin").fetchall()
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
    assert complete(store).receipt is not None
    with closing(prepared.plans.connect(path)) as db:
        for sql in (
            "DELETE FROM restore_safety_completed",
            "UPDATE restore_safety_completed SET earlier_evidence=zeroblob(32)",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


_WORKER = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_safety_done_store import RestoreSafetyDoneStore

with RestoreSafetyDoneStore.open(Path(sys.argv[1]), RepositoryId(b'r'*32)) as store:
    def die(event):
        if event == sys.argv[2]:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    store.complete_restore(WorkspaceId(b'w'*16), key=b'original restore', expected_serial=12)
"""


@pytest.mark.parametrize(
    "cut",
    (
        "restore-safety-done-before-commit",
        "journal-sync",
        "restore-safety-done-committed",
    ),
)
def test_interrupt_done_retention_and_release_are_atomic(
    published, tmp_path, probe, cut
):
    store, path, work, earlier, _, _, result = published
    state = store.workspace(SPACE)
    originals = [
        earlier / "0" / "original-link",
        earlier.with_name("1") / "3",
        work / "f",
    ]
    inodes = [node.lstat().st_ino for node in originals]
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "safety-done.so"
        importlib.import_module("persistent_attachment_boundaries").compile_faults(shim)
        env.update(
            LD_PRELOAD=str(shim),
            M1B1_FAULT_FILE=str(path / "metadata.sqlite3-journal"),
            M1B1_FAULT_MODE="kill-sync",
        )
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
            RestoreSafetyDoneReader.open(path, REPO)
    finished = cut == "restore-safety-done-committed"
    with RestoreSafetyDoneStore.open(path, REPO) as reopened:
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute(
                "SELECT count(*) FROM restore_safety_completed"
            ).fetchone() == (int(finished),)
            assert db.execute(
                "SELECT count(*) FROM restore_active_owner"
            ).fetchone() == (int(not finished),)
            assert db.execute(
                "SELECT count(*) FROM restore_completed_pin WHERE role LIKE 'safety-done-%-evidence'"
            ).fetchone() == (2 * int(finished),)
        done = complete(reopened)
        assert complete(reopened) == done
        assert done.receipt.switched == result.receipt
        assert reopened.workspace(SPACE) == state
        next_save = prepared.plans.save(reopened, b"new Save after Done", b"new Save")
        assert reopened.workspace(SPACE).cursor == next_save.capture
        assert complete(reopened) == done
    with RestoreSafetyDoneReader.open(path, REPO) as reader:
        assert reader.inspect_completed(SPACE, KEY) == done
    assert [node.lstat().st_ino for node in originals] == inodes
