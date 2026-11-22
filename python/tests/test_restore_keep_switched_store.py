"""Verify Keep current Save selection, publication and original-key recovery."""

import importlib
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
import test_restore_committed_store as original_switch
import test_restore_prepared_store as prepared
import test_restore_recovery_store as recovery
from yeokcham import restore_recovery_store
from yeokcham.attachment_control import AttachmentToken
from yeokcham.errors import Code, ContentError
from yeokcham.object_files import StoreError
from yeokcham.private_store import MAX_SEQUENCE
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_keep_switched_store import (
    RestoreKeepSwitchedReader,
    RestoreKeepSwitchedStore,
)
from yeokcham.restore_operation_progress import OperationAction, PauseReason

REPO, SPACE, KEY, CHECKPOINT = (
    prepared.REPO,
    prepared.SPACE,
    prepared.KEY,
    prepared.CHECKPOINT,
)
probe = prepared.probe


@pytest.fixture
def materialized(tmp_path):
    for store, path, work, operation, _, _, _ in prepared.make_operation(
        tmp_path, RestoreKeepSwitchedStore
    ):
        staged = prepared.stage(store)
        ready = prepared.prepare(store, staged)
        store.begin_applying(
            SPACE,
            key=KEY,
            expected_serial=1,
            confirmation=RestoreConfirmation(
                operation.identity, staged.identity, staged.nonce
            ),
        )
        store.apply_next(SPACE, key=KEY, expected_serial=2)
        store.cancel_restore(SPACE, key=KEY, expected_serial=3)
        (work / "unexpected").write_bytes(b"recovery work")
        recovery.begin(store, recovery.prepare(store))
        result = store.keep_current_files(SPACE, key=KEY, expected_serial=5)
        assert result.proof is not None
        yield store, path, work, ready, result


def switch(store, serial=6):
    return store.commit_restore(SPACE, key=KEY, expected_serial=serial)


def test_publishes_independent_safety_and_recovery_saves_and_selects_recovery(
    materialized, monkeypatch
):
    store, path, work, prepared_restore, result = materialized
    intent = result.operation.plan.intent
    preimage = store.workspace(SPACE)
    kept_file = prepared.generation(path, result.operation) / "0" / "original-link"
    inode = kept_file.lstat().st_ino
    (work / "unexpected").write_bytes(b"later private work")

    def unexpected_survey(*args, **kwargs):
        pytest.fail("metadata publication tried to survey the live workspace")

    monkeypatch.setattr(restore_recovery_store, "survey_recovery", unexpected_survey)
    switched = switch(store)
    receipt = switched.receipt
    assert receipt.label == "Switched"
    assert switched.operation.progress.action is OperationAction.RECOVERY_COMMIT
    assert switched.operation.progress.serial == 7
    assert receipt.target.identity.sequence == preimage.next_sequence
    assert receipt.target.parent == receipt.safety.parent == intent.source
    assert receipt.target.snapshot == result.proof.state
    assert receipt.safety.identity.sequence == prepared_restore.reserved_sequence
    assert receipt.safety.snapshot != receipt.target.snapshot
    assert receipt.version == preimage.version + 1
    assert store.workspace(SPACE).cursor == receipt.target.identity
    assert store.workspace(SPACE).next_sequence == receipt.target.identity.sequence + 1
    assert (work / "unexpected").read_bytes() == b"later private work"
    assert kept_file.lstat().st_ino == inode
    with RestoreKeepSwitchedReader.open(path, REPO) as reader:
        assert reader.inspect_committed(SPACE, KEY) == switched
        assert reader.inspect_materialized(SPACE, KEY) == result
        assert reader.inspect_completed(SPACE, KEY) is None
        assert reader.history(SPACE)[-2:] == (receipt.safety, receipt.target)
        assert (
            reader.read_snapshot(receipt.target.identity, max_file_bytes=100)[
                b"unexpected",
            ].data
            == b"recovery work"
        )
        assert (
            reader.read_snapshot(receipt.safety.identity, max_file_bytes=100)[
                b"remove",
                b"only-copy",
            ].data
            == b"precious"
        )
    assert switch(store) == switched
    assert store.keep_current_files(SPACE, key=KEY, expected_serial=5) == result
    with pytest.raises(StoreError, match="Stale"):
        switch(store, 7)
    with pytest.raises(StoreError, match="Stale"):
        store.complete_restore(SPACE, key=KEY, expected_serial=7)
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"ordinary", b"still locked")


def make_choice(
    tmp_path,
    *,
    matched,
    original_dirty=True,
    seed=None,
    recovered=b"older",
    writer=RestoreKeepSwitchedStore,
):
    path, live, staging = (tmp_path / name for name in ("store", "live", "provision"))
    live.mkdir(mode=0o700)
    staging.mkdir(mode=0o700)
    with writer.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        attachment = store.attach(
            SPACE,
            parent=live,
            staging=staging,
            leaf=b"report",
            key=b"attach",
            token=AttachmentToken(b"t" * 16),
        )
        older = prepared.plans.save(store, b"older", b"earlier")
        prepared.plans.save(store, b"new contents", b"middle")
        source_bytes = b"older" if matched else b"current"
        source = prepared.plans.save(store, source_bytes, b"source")
        if seed is not None:
            original_switch.set_space_counter(path, "next_seq", seed)
        store.record_plan(
            expected=store.workspace(SPACE),
            attachment=attachment,
            target=older.capture,
            target_state=older.snapshot,
            key=KEY,
        )
        store.start_operation(SPACE, key=KEY)
        work = live / "report" / "f"
        work.write_bytes(b"unsaved" if original_dirty else source_bytes)
        saved = store.retain_state(
            SPACE, key=KEY, capture_key=CHECKPOINT, expected_serial=0
        )
        owner = prepared.prepare(store, prepared.stage(store))
        work.write_bytes(b"temporary edit")
        work.write_bytes(recovered)
        assert store.cancel_restore(SPACE, key=KEY, expected_serial=1).receipt is None
        recovery.begin(store, recovery.prepare(store, 2))
        result = store.keep_current_files(SPACE, key=KEY, expected_serial=3)
        yield store, path, older, source, saved, owner, result


def test_matches_exact_preoperation_save_among_equal_state_occurrences(tmp_path):
    for store, path, older, source, safety, owner, proof in make_choice(
        tmp_path, matched=True
    ):
        state = store.workspace(SPACE)
        assert older.snapshot == source.snapshot == proof.proof.state
        assert older.capture != source.capture
        receipt = switch(store, 4).receipt
        assert receipt.target.identity == source.capture
        assert receipt.safety.identity.sequence == owner.reserved_sequence
        assert receipt.safety.snapshot == safety.working
        assert store.workspace(SPACE).next_sequence == state.next_sequence
        assert store.workspace(SPACE).version == state.version + 1
        with RestoreKeepSwitchedReader.open(path, REPO) as reader:
            assert len(reader.history(SPACE)) == 4
            assert reader.verify_materialized(SPACE, KEY) == proof


def test_matching_an_older_save_still_publishes_the_recovery_save(tmp_path):
    for store, path, older, source, _, owner, proof in make_choice(
        tmp_path, matched=False, original_dirty=False
    ):
        state = store.workspace(SPACE)
        assert owner.reserved_sequence is None
        assert proof.proof.state == older.snapshot != source.snapshot
        receipt = switch(store, 4).receipt
        assert receipt.target.identity != older.capture
        assert receipt.target.identity.sequence == state.next_sequence
        assert receipt.target.parent == source.capture
        assert receipt.target.snapshot == older.snapshot
        assert receipt.safety is None
        with RestoreKeepSwitchedReader.open(path, REPO) as reader:
            assert len(reader.history(SPACE)) == 4


def test_missing_pinned_evidence_pauses_and_retries_without_consuming_allocator(
    materialized,
):
    store, path, work, _, proof = materialized
    state = store.workspace(SPACE)
    member = path / "objects" / proof.proof.retained_state.hex()
    backup = path.parent / "kept-retained-root"
    member.rename(backup)
    paused = switch(store)
    assert paused.receipt is None
    assert paused.operation.progress.reason is PauseReason.EVIDENCE_UNAVAILABLE
    assert store.workspace(SPACE) == state
    assert switch(store) == paused
    with RestoreKeepSwitchedReader.open(path, REPO) as reader:
        assert reader.inspect_committed(SPACE, KEY) is None
        assert reader.inspect_materialized(SPACE, KEY) == proof
        assert (
            reader.inspect_recovery(SPACE, KEY).blocker
            is PauseReason.EVIDENCE_UNAVAILABLE
        )
        assert len(reader.history(SPACE)) == 2
    with pytest.raises(ContentError) as unavailable:
        store.resume_commit(SPACE, key=KEY, expected_serial=7)
    assert unavailable.value.code is Code.UNAVAILABLE
    backup.rename(member)
    resumed = store.resume_commit(SPACE, key=KEY, expected_serial=7)
    assert resumed.progress.action is OperationAction.RECOVERY_COMMIT_RESUME
    assert store.resume_commit(SPACE, key=KEY, expected_serial=7) == resumed
    (work / "later").write_bytes(b"keep this")
    published = switch(store, 8)
    assert published.receipt.target.identity.sequence == state.next_sequence
    assert switch(store, 8) == published
    assert switch(store) == paused
    assert (work / "later").read_bytes() == b"keep this"


@pytest.mark.parametrize(
    "case", ["last recovery", "no recovery slot", "matching source"]
)
def test_allocator_boundary_never_reuses_the_original_safety_reservation(
    tmp_path, case
):
    seed = MAX_SEQUENCE - (2 if case == "last recovery" else 1)
    for store, path, _, source, _, owner, _ in make_choice(
        tmp_path, matched=case == "matching source", seed=seed
    ):
        assert owner.reserved_sequence == seed
        preimage = store.workspace(SPACE)
        if case == "no recovery slot":
            assert preimage.next_sequence is None
            with pytest.raises(StoreError, match="Exhausted"):
                switch(store, 4)
            assert store.workspace(SPACE) == preimage
            with RestoreKeepSwitchedReader.open(path, REPO) as reader:
                assert reader.inspect_committed(SPACE, KEY) is None
                assert len(reader.history(SPACE)) == 3
        else:
            receipt = switch(store, 4).receipt
            assert receipt.safety.identity.sequence == seed
            if case == "last recovery":
                assert receipt.target.identity.sequence == MAX_SEQUENCE - 1
            else:
                assert receipt.target.identity == source.capture
            assert store.workspace(SPACE).next_sequence is None


def test_safety_and_recovery_keep_separate_origins_when_states_match(tmp_path):
    for store, path, _, source, _, owner, _ in make_choice(
        tmp_path, matched=False, recovered=b"unsaved"
    ):
        receipt = switch(store, 4).receipt
        assert receipt.safety.identity.sequence == owner.reserved_sequence
        assert receipt.target.identity != receipt.safety.identity
        assert receipt.safety.parent == receipt.target.parent == source.capture
        assert receipt.safety.snapshot == receipt.target.snapshot
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute(
                "SELECT keep_role FROM save WHERE keep_operation IS NOT NULL ORDER BY seq"
            ).fetchall() == [("safety",), ("recovery",)]


def test_sql_requires_exact_result_reservation_and_event_in_one_transaction(
    materialized,
):
    store, path, _, owner, proof = materialized
    op = proof.operation.identity.raw
    state = store.workspace(SPACE)
    recovery_seq = state.next_sequence
    args = (
        op,
        1,
        7,
        proof.proof.digest,
        SPACE.raw,
        KEY,
        recovery_seq,
        proof.proof.state.raw,
        owner.reserved_sequence,
        recovery_seq,
        state.version + 1,
    )
    insert = "INSERT INTO restore_keep_committed VALUES(?,?,?,?,?,?,?,?,?,?,?)"
    with closing(prepared.plans.connect(path)) as db:
        for wrong in (
            (op, 2, *args[2:]),
            (*args[:5], b"wrong key", *args[6:]),
            (*args[:6], proof.operation.plan.intent.source.sequence, *args[7:]),
            (*args[:8], None, *args[9:]),
            (*args[:9], recovery_seq + 1, args[-1]),
        ):
            with pytest.raises(sqlite3.IntegrityError, match="exact confirmed State"):
                db.execute(insert, wrong)
        with pytest.raises(sqlite3.IntegrityError, match="predecessor and authority"):
            db.execute(
                """INSERT INTO restore_operation_event VALUES
                   (?,7,'recovery-commit','committed',NULL)""",
                (op,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="exact request or consumed"):
            db.execute(
                """INSERT INTO save(space,seq,parent,snapshot,keep_operation,keep_role)
                   VALUES(?,?,?,?,?,'recovery')""",
                (
                    SPACE.raw,
                    recovery_seq,
                    state.cursor.sequence,
                    proof.proof.state.raw,
                    op,
                ),
            )
        db.execute("BEGIN IMMEDIATE")
        db.execute(insert, args)
        assert db.execute(
            "SELECT count(*) FROM save WHERE keep_operation=?", (op,)
        ).fetchone() == (2,)
        assert db.execute(
            "SELECT cursor,version,next_seq FROM space WHERE id=?", (SPACE.raw,)
        ).fetchone() == (
            recovery_seq,
            state.version + 1,
            recovery_seq + 1,
        )
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
    assert store.workspace(SPACE) == state
    with RestoreKeepSwitchedReader.open(path, REPO) as reader:
        assert len(reader.history(SPACE)) == 2
        assert reader.inspect_committed(SPACE, KEY) is None
    assert switch(store).receipt is not None
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        for sql in (
            "DELETE FROM restore_keep_committed",
            "UPDATE restore_keep_committed SET recovery_seq=NULL",
            "UPDATE save SET keep_role='safety' WHERE keep_role='recovery'",
            "UPDATE space SET next_seq=next_seq+1",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql)


_WORKER = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_keep_switched_store import RestoreKeepSwitchedStore
path, cut = Path(sys.argv[1]), sys.argv[2]
with RestoreKeepSwitchedStore.open(path, RepositoryId(b'r'*32)) as store:
    def die(event):
        if event == cut:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    store.commit_restore(WorkspaceId(b'w'*16), key=b'original restore', expected_serial=6)
"""


@pytest.mark.parametrize(
    "cut",
    (
        "restore-keep-switch-before-commit",
        "journal-sync",
        "restore-keep-switch-committed",
    ),
)
def test_interruption_recovers_all_saves_and_cursor_under_original_key(
    materialized, tmp_path, probe, cut
):
    store, path, work, owner, proof = materialized
    state = store.workspace(SPACE)
    original = prepared.generation(path, proof.operation) / "0" / "original-link"
    inode = original.lstat().st_ino
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "keep-switch.so"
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
            RestoreKeepSwitchedReader.open(path, REPO)
    (work / "after interruption").write_bytes(b"later work survives")
    published = cut == "restore-keep-switch-committed"
    with RestoreKeepSwitchedStore.open(path, REPO) as reopened:
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute(
                "SELECT count(*) FROM restore_keep_committed"
            ).fetchone() == (int(published),)
            assert db.execute(
                "SELECT count(*) FROM save WHERE keep_operation IS NOT NULL"
            ).fetchone() == (2 * int(published),)
            assert db.execute(
                "SELECT count(*) FROM restore_operation_event WHERE action='recovery-commit'"
            ).fetchone() == (int(published),)
        now = reopened.workspace(SPACE)
        assert now.version == state.version + int(published)
        assert now.cursor.sequence == (
            state.next_sequence if published else state.cursor.sequence
        )
        assert now.next_sequence == state.next_sequence + int(published)
        result = switch(reopened)
        assert result.receipt.target.identity.sequence == state.next_sequence
        assert result.receipt.safety.identity.sequence == owner.reserved_sequence
        assert switch(reopened) == result
    with RestoreKeepSwitchedReader.open(path, REPO) as reader:
        assert reader.inspect_committed(SPACE, KEY) == result
        assert reader.inspect_materialized(SPACE, KEY) == proof
        assert len(reader.history(SPACE)) == 4
    assert original.lstat().st_ino == inode
    assert (work / "after interruption").read_bytes() == b"later work survives"
