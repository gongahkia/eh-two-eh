"""Verify final Keep current retention, release and original-serial replay."""

import errno
import importlib
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
import test_restore_keep_switched_store as keep_switch
import test_restore_prepared_store as prepared
import test_restore_recovery_store as recovery
from yeokcham import restore_recovery_native
from yeokcham.attachment_control import AttachmentClaimId, AttachmentSealId
from yeokcham.attachment_writer import AttachmentReceipt
from yeokcham.errors import ContentError
from yeokcham.identities import ContentId
from yeokcham.object_files import StoreError
from yeokcham.private_store import MAX_SEQUENCE
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_apply_native import ApplySyncError
from yeokcham.restore_keep_done_store import RestoreKeepDoneReader, RestoreKeepDoneStore
from yeokcham.restore_operation_progress import (
    OperationAction,
    OperationPhase,
    PauseReason,
)
from yeokcham.restore_recovery_store import _read_evidence

REPO, SPACE, KEY, CHECKPOINT = (
    prepared.REPO,
    prepared.SPACE,
    prepared.KEY,
    prepared.CHECKPOINT,
)
probe = prepared.probe


def make_switch(tmp_path, *, another_generation=False):
    for store, path, work, original, _, checkpoint, _ in prepared.make_operation(
        tmp_path, RestoreKeepDoneStore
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
        (work / "unexpected").write_bytes(b"kept recovery work")
        older = recovery.prepare(store)
        generation = recovery.begin(store, older)
        if another_generation:
            store.pause_recovery(SPACE, key=KEY, expected_serial=5)
            (work / "unexpected").write_bytes(b"newer recovery work")
            generation = recovery.begin(store, recovery.prepare(store, 6))
        serial = generation.operation.progress.serial
        proof = store.keep_current_files(SPACE, key=KEY, expected_serial=serial)
        switched = store.commit_restore(SPACE, key=KEY, expected_serial=serial + 1)
        stage = prepared.generation(path, original)
        yield (
            store,
            path,
            work,
            stage,
            checkpoint,
            pair,
            older,
            generation,
            proof,
            switched,
        )


@pytest.fixture
def switched(tmp_path):
    yield from make_switch(tmp_path)


def done(store, serial=7):
    return store.complete_restore(SPACE, key=KEY, expected_serial=serial)


def pin_rows(path, operation, view):
    with closing(prepared.plans.connect(path)) as db:
        return set(
            db.execute(
                f"SELECT role,root FROM {view} WHERE operation=?", (operation.raw,)
            )
        )


def test_done_records_final_inventory_releases_space_and_replays_after_later_work(
    switched, monkeypatch
):
    store, path, work, stage, checkpoint, pair, _, generation, proof, switch = switched
    state = store.workspace(SPACE)
    op = switch.operation.identity
    link = stage / "0" / "original-link"
    inode = link.lstat().st_ino
    (work / "later").write_bytes(b"this edit came after Switched")
    roots = pin_rows(path, op, "restore_operation_root")
    assert not pin_rows(path, op, "restore_completed_pin")
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"ordinary", b"same Space")
    with pytest.raises(StoreError, match="Stale"):
        done(store, 6)

    def unexpected_live_survey(*args, **kwargs):
        pytest.fail("Done attempted a fresh working-tree observation")

    monkeypatch.setattr(
        restore_recovery_native, "observe_attached", unexpected_live_survey
    )
    result = done(store)
    assert result.operation.progress.phase is OperationPhase.COMPLETED
    assert result.operation.progress.action is OperationAction.RECOVERY_COMPLETE
    assert result.operation.progress.serial == 8
    assert result.receipt.label == "Done"
    assert result.receipt.switched == switch.receipt
    assert result.receipt.retained_state == proof.proof.retained_state
    assert store.workspace(SPACE) == state
    assert link.lstat().st_ino == inode and os.readlink(link) == "../f"
    assert (work / "later").read_bytes() == b"this edit came after Switched"

    with closing(prepared.plans.connect(path)) as db:
        kept = db.execute(
            "SELECT generation,committed_serial,retained,prior_digest,evidence,evidence_digest "
            "FROM restore_keep_completed WHERE operation=?",
            (op.raw,),
        ).fetchone()
        assert kept[:4] == (
            generation.draft.intent.generation,
            7,
            generation.draft.stage_state.raw,
            generation.draft.stage_digest,
        )
        assert db.execute("SELECT * FROM restore_active_owner").fetchall() == []
    assert pin_rows(path, op, "restore_completed_pin") == (
        roots | {("keep-done-evidence", kept[4])}
    )
    assert (
        store.retain_state(
            SPACE,
            key=KEY,
            capture_key=CHECKPOINT,
            expected_serial=0,
        )
        == checkpoint
    )
    with pytest.raises(StoreError, match="retention is closed"):
        store.retain_state(SPACE, key=KEY, capture_key=b"late", expected_serial=8)

    ordinary = prepared.plans.save(store, b"ordinary", b"same Space")
    assert ordinary.capture.sequence == state.next_sequence
    with RestoreKeepDoneReader.open(path, REPO) as reader:
        final = _read_evidence(reader._metadata, ContentId(kept[4]))
        assert restore_recovery_native.stage_digest(final) == kept[5]
        assert reader.history(SPACE)[-1].parent == switch.receipt.target.identity
        assert reader.inspect_completed(SPACE, KEY) == result
        assert reader.inspect_committed(SPACE, KEY) == switch
        assert reader.inspect_materialized(SPACE, KEY) == proof
        assert reader.inspect_pair(SPACE, KEY, 0) == pair
        assert reader.inspect_recovery_generation(SPACE, KEY, 1) == generation
        assert reader.inspect_recovery(SPACE, KEY).blocker is None

    intent = proof.operation.plan.intent
    new_key = b"another restore"
    store.record_plan(
        expected=store.workspace(SPACE),
        attachment=AttachmentReceipt(
            AttachmentClaimId(intent.attachment_claim),
            AttachmentSealId(intent.attachment_seal),
        ),
        target=switch.receipt.target.identity,
        target_state=switch.receipt.target.snapshot,
        key=new_key,
    )
    new_operation = store.start_operation(SPACE, key=new_key)
    store.retain_state(SPACE, key=new_key, capture_key=CHECKPOINT, expected_serial=0)
    new_plan = store.stage_restore(
        SPACE, key=new_key, capture_key=CHECKPOINT, expected_serial=0
    )
    store.prepare_restore(SPACE, key=new_key, plan=new_plan.identity, expected_serial=0)
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == [
            (new_operation.identity.raw,)
        ]
    assert done(store) == result
    assert store.commit_restore(SPACE, key=KEY, expected_serial=6) == switch
    assert store.materialize_restore(SPACE, key=KEY, expected_serial=5) == proof
    with pytest.raises(StoreError, match="Stale"):
        done(store, 8)


def test_done_rechecks_only_private_stage_even_if_the_live_root_moved(switched):
    store, _, work, stage, _, _, _, _, _, switch = switched
    moved = work.with_name("moved")
    work.rename(moved)
    work.mkdir()
    (work / "foreign").write_bytes(b"leave the replacement alone")
    assert done(store).receipt.switched == switch.receipt
    assert (work / "foreign").read_bytes() == b"leave the replacement alone"
    assert (moved / "unexpected").read_bytes() == b"kept recovery work"
    assert os.readlink(stage / "0" / "original-link") == "../f"


def test_same_bytes_foreign_entry_pauses_until_original_is_back(switched):
    store, path, work, stage, _, _, _, _, _, switch = switched
    link = stage / "0" / "original-link"
    kept = work.parent / "displaced symlink"
    inode = link.lstat().st_ino
    link.rename(kept)
    link.symlink_to("../f")
    foreign_inode = link.lstat().st_ino
    paused = done(store)
    assert paused.receipt is None
    assert paused.operation.progress.reason is PauseReason.RETENTION_UNVERIFIED
    assert done(store) == paused
    assert not pin_rows(path, switch.operation.identity, "restore_completed_pin")
    with RestoreKeepDoneReader.open(path, REPO) as reader:
        assert reader.inspect_completed(SPACE, KEY) is None
        assert reader.inspect_committed(SPACE, KEY) == switch
        assert (
            reader.inspect_recovery(SPACE, KEY).blocker
            is PauseReason.RETENTION_UNVERIFIED
        )
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"ordinary", b"blocked")
    with pytest.raises(StoreError, match="confirmed inventory"):
        store.resume_completion(SPACE, key=KEY, expected_serial=8)
    foreign = work.parent / "foreign kept"
    link.rename(foreign)
    kept.rename(link)
    resumed = store.resume_completion(SPACE, key=KEY, expected_serial=8)
    assert resumed.progress.phase is OperationPhase.COMMITTED
    result = done(store, 9)
    assert result.receipt.switched == switch.receipt
    assert store.resume_completion(SPACE, key=KEY, expected_serial=8) == resumed
    assert done(store) == paused
    assert done(store, 9) == result
    assert foreign.lstat().st_ino == foreign_inode
    assert link.lstat().st_ino == inode


@pytest.mark.parametrize("fault", ["stage race", "sync error"])
def test_keep_done_requires_positive_sync_and_a_stable_final_inventory(
    switched, monkeypatch, fault
):
    store, path, _, stage, _, _, _, _, _, switch = switched
    if fault == "stage race":

        def change(event):
            if event == "restore-keep-retention-synced":
                (stage / "late work").write_bytes(b"preserve foreign work")

        monkeypatch.setattr(store._metadata, "_event", change)
        reason = PauseReason.RETENTION_UNVERIFIED
    else:

        def fail(_):
            raise ApplySyncError(OSError(errno.EIO, "failed retained stage sync"))

        monkeypatch.setattr(restore_recovery_native, "_fsync", fail)
        reason = PauseReason.DURABILITY_UNVERIFIED
    result = done(store)
    assert result.receipt is None
    assert result.operation.progress.reason is reason
    assert not pin_rows(path, switch.operation.identity, "restore_completed_pin")
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"ordinary", b"blocked")
    if fault == "stage race":
        assert (stage / "late work").read_bytes() == b"preserve foreign work"


def test_earlier_recovery_pins_are_verified_and_preserved(tmp_path):
    for store, path, _, _, _, _, older, latest, proof, switched in make_switch(
        tmp_path, another_generation=True
    ):
        state = store.workspace(SPACE)
        root = path / "objects" / older.intent.result.hex()
        backup = path.parent / "older live snapshot"
        root.rename(backup)
        paused = done(store, 9)
        assert paused.receipt is None
        assert paused.operation.progress.reason is PauseReason.EVIDENCE_UNAVAILABLE
        assert store.workspace(SPACE) == state
        with pytest.raises(ContentError):
            store.resume_completion(SPACE, key=KEY, expected_serial=10)
        backup.rename(root)
        store.resume_completion(SPACE, key=KEY, expected_serial=10)
        result = done(store, 11)
        assert result.receipt.switched == switched.receipt
        assert ("recovery-live", older.intent.result.raw) in pin_rows(
            path, switched.operation.identity, "restore_completed_pin"
        )
        assert proof.proof.state == latest.draft.intent.result
        with RestoreKeepDoneReader.open(path, REPO) as reader:
            assert (
                reader.read_recovery_tree(SPACE, KEY, 4, max_file_bytes=100)[
                    b"unexpected",
                ].data
                == b"kept recovery work"
            )


@pytest.mark.parametrize("matched", [True, False])
def test_done_releases_matching_save_and_new_save_with_an_exhausted_allocator(
    tmp_path, matched
):
    seed = MAX_SEQUENCE - (1 if matched else 2)
    for store, path, _, source, _, _, proof in keep_switch.make_choice(
        tmp_path, matched=matched, seed=seed, writer=RestoreKeepDoneStore
    ):
        switch = store.commit_restore(SPACE, key=KEY, expected_serial=4)
        preimage = store.workspace(SPACE)
        assert preimage.next_sequence is None
        if matched:
            assert switch.receipt.target.identity == source.capture
        else:
            assert switch.receipt.target.identity.sequence == MAX_SEQUENCE - 1
        result = done(store, 5)
        assert result.receipt.switched == switch.receipt
        assert store.workspace(SPACE) == preimage
        with RestoreKeepDoneReader.open(path, REPO) as reader:
            assert reader.inspect_completed(SPACE, KEY) == result
            assert reader.inspect_materialized(SPACE, KEY) == proof
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute(
                "SELECT count(*) FROM restore_active_owner"
            ).fetchone() == (0,)


def test_sql_requires_matching_retention_and_done_event_before_release(switched):
    store, path, _, _, _, _, _, generation, proof, switch = switched
    op = switch.operation.identity.raw
    draft = generation.draft
    insert = "INSERT INTO restore_keep_completed VALUES(?,?,?,?,?,?,?,?,?)"
    with closing(prepared.plans.connect(path)) as db:
        stage = db.execute(
            "SELECT generation FROM restore_staged WHERE operation=?", (op,)
        ).fetchone()[0]
        args = (
            op,
            draft.intent.generation,
            8,
            7,
            stage,
            draft.stage_state.raw,
            draft.stage_digest,
            draft.stage_evidence.raw,
            draft.stage_digest,
        )
        for wrong in (
            (op, 2, *args[2:]),
            (op, 1, 8, 6, *args[4:]),
            (*args[:4], b"wrong stage", *args[5:]),
            (*args[:5], proof.proof.state.raw, *args[6:]),
            (*args[:6], b"x" * 32, *args[7:]),
        ):
            with pytest.raises(
                sqlite3.IntegrityError, match="exact Switched generation"
            ):
                db.execute(insert, wrong)
        with pytest.raises(sqlite3.IntegrityError, match="predecessor and authority"):
            db.execute(
                """INSERT INTO restore_operation_event VALUES
                   (?,8,'recovery-complete','completed',NULL)""",
                (op,),
            )
        db.execute("BEGIN IMMEDIATE")
        db.execute(insert, args)
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == [
            (op,)
        ]
        assert db.execute("SELECT * FROM restore_completed_pin").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
        assert db.execute("SELECT count(*) FROM restore_keep_completed").fetchone() == (
            0,
        )
    assert done(store).receipt is not None
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT * FROM restore_active_owner").fetchall() == []
        for sql in (
            "DELETE FROM restore_keep_completed",
            "UPDATE restore_keep_completed SET retained=zeroblob(32)",
            "UPDATE space SET next_seq=next_seq+1",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql)
        with pytest.raises(sqlite3.IntegrityError, match="retention is closed"):
            db.execute(
                "INSERT INTO restore_retention VALUES(?,?,?,?,?,?)",
                (
                    op,
                    b"late checkpoint",
                    8,
                    proof.operation.plan.intent.source_state.raw,
                    proof.operation.plan.intent.target_state.raw,
                    proof.proof.state.raw,
                ),
            )


_WORKER = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_keep_done_store import RestoreKeepDoneStore
path, cut = Path(sys.argv[1]), sys.argv[2]
with RestoreKeepDoneStore.open(path, RepositoryId(b'r'*32)) as store:
    def die(event):
        if event == cut:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    store.complete_restore(WorkspaceId(b'w'*16), key=b'original restore', expected_serial=7)
"""


@pytest.mark.parametrize(
    "cut",
    ("restore-keep-done-before-commit", "journal-sync", "restore-keep-done-committed"),
)
def test_interruption_recovers_final_retention_and_release_together(
    switched, tmp_path, probe, cut
):
    store, path, work, stage, _, _, _, _, proof, switch = switched
    state = store.workspace(SPACE)
    link = stage / "0" / "original-link"
    inode = link.lstat().st_ino
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "keep-done.so"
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
            RestoreKeepDoneReader.open(path, REPO)
    (work / "later").write_bytes(b"saved outside the old operation")
    published = cut == "restore-keep-done-committed"
    with RestoreKeepDoneStore.open(path, REPO) as reopened:
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute(
                "SELECT count(*) FROM restore_keep_completed"
            ).fetchone() == (int(published),)
            assert db.execute(
                "SELECT count(*) FROM restore_active_owner"
            ).fetchone() == (int(not published),)
            assert db.execute(
                "SELECT count(*) FROM restore_operation_event WHERE action='recovery-complete'"
            ).fetchone() == (int(published),)
        assert (
            bool(pin_rows(path, switch.operation.identity, "restore_completed_pin"))
            is published
        )
        assert reopened.workspace(SPACE) == state
        if not published:
            with pytest.raises(StoreError, match="Busy"):
                prepared.plans.save(reopened, b"ordinary", b"after recovery")
        result = done(reopened)
        assert result.receipt.switched == switch.receipt
        prepared.plans.save(reopened, b"ordinary", b"after recovery")
        assert done(reopened) == result
    with RestoreKeepDoneReader.open(path, REPO) as reader:
        assert reader.inspect_completed(SPACE, KEY) == result
        assert reader.inspect_committed(SPACE, KEY) == switch
        assert reader.inspect_materialized(SPACE, KEY) == proof
    assert link.lstat().st_ino == inode
    assert (work / "later").read_bytes() == b"saved outside the old operation"
