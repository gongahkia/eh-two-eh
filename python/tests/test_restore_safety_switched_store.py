"""Verify exact Safety Save selection, atomic publication and replay."""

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
import test_restore_safety_materialized_store as materialized
import test_restore_safety_moves_store as moves
import test_restore_safety_store as safety
from yeokcham.errors import ContentError
from yeokcham.object_files import StoreError
from yeokcham.private_store import MAX_SEQUENCE
from yeokcham.restore_operation_progress import OperationAction, OperationPhase
from yeokcham.restore_safety_switched_store import (
    RestoreSafetySwitchedReader,
    RestoreSafetySwitchedStore,
)

REPO, SPACE, KEY = first.REPO, first.SPACE, first.KEY
probe = prepared.probe


def finish_moves(store, ready):
    serial = ready.operation.progress.serial
    for _ in ready.plan.intent.actions:
        step = moves.apply(store, serial)
        assert step.pair is not None
        serial = step.operation.progress.serial
    result = materialized.materialize(store, serial)
    assert result.proof is not None
    return result


@pytest.fixture
def armed(tmp_path):
    yield from first.make_ready(
        tmp_path,
        writer=RestoreSafetySwitchedStore,
        edit=moves.prepare_multiple,
    )


@pytest.fixture
def verified(armed):
    store, path, work, earlier, ready = armed
    return store, path, work, earlier, ready, finish_moves(store, ready)


def switch(store, serial=11, key=KEY):
    return store.commit_restore(SPACE, key=key, expected_serial=serial)


def test_switched_publishes_both_saves_as_siblings_and_keeps_ownership(verified):
    store, path, work, earlier, ready, proof = verified
    before = store.workspace(SPACE)
    with RestoreSafetySwitchedReader.open(path, REPO) as reader:
        history = reader.history(SPACE)
        assert reader.inspect_committed(SPACE, KEY) is None
    numbered = earlier.with_name("1")
    paths = (
        work / "f",
        numbered / "0",
        numbered / "1",
        numbered / "3",
        earlier / "0" / "original-link",
    )
    inodes = [node.lstat().st_ino for node in paths]
    with pytest.raises(StoreError):
        switch(store, key=b"different key")
    with pytest.raises(StoreError):
        switch(store, 10)
    result = switch(store)
    assert result.operation.progress.projection() == (
        12,
        "recovery-safety-commit",
        "committed",
        None,
    )
    assert result.operation.identity == ready.operation.identity
    receipt = result.receipt
    assert receipt.label == "Switched"
    assert receipt.target == receipt.safety
    assert receipt.target.snapshot == proof.proof.state == ready.plan.intent.safety
    assert receipt.recovery.snapshot == ready.plan.draft.observed_state
    assert receipt.recovery.identity.sequence == ready.reserved_sequence
    assert receipt.target.identity.sequence == before.next_sequence - 2
    assert receipt.target.parent == receipt.recovery.parent == before.cursor
    assert receipt.recovery.identity != receipt.target.identity
    assert receipt.version == before.version + 1
    after = store.workspace(SPACE)
    assert after.cursor == receipt.target.identity and after.version == receipt.version
    assert after.next_sequence == before.next_sequence
    assert [node.lstat().st_ino for node in paths] == inodes
    assert (numbered / "3").read_bytes() == b"keep me"
    with RestoreSafetySwitchedReader.open(path, REPO) as reader:
        assert reader.inspect_committed(SPACE, KEY) == result
        assert reader.verify_materialized(SPACE, KEY) == proof
        assert reader.history(SPACE) == (*history, receipt.safety, receipt.recovery)
        assert (
            reader.read_snapshot(receipt.recovery.identity, max_file_bytes=100)[
                b"unexpected",
            ].data
            == b"keep me"
        )
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == [
            (result.operation.identity.raw,)
        ]
        assert db.execute(
            "SELECT safety_role,seq FROM save WHERE safety_operation=? ORDER BY seq",
            (result.operation.identity.raw,),
        ).fetchall() == [
            ("safety", receipt.safety.identity.sequence),
            ("recovery", receipt.recovery.identity.sequence),
        ]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"still owned", b"ordinary")
    (work / "later").write_bytes(b"private edit")
    assert switch(store) == result
    assert materialized.materialize(store) == proof


def test_switch_is_metadata_only_after_materialized(verified):
    store, path, work, earlier, _, proof = verified
    moved_live = work.with_name("live copied elsewhere")
    moved_stage = earlier.with_name("retained stage held aside")
    work.rename(moved_live)
    earlier.rename(moved_stage)
    live_bytes = b"edit after Materialized"
    (moved_live / "f").write_bytes(live_bytes)
    result = switch(store)
    assert result.receipt.target.snapshot == proof.proof.state
    assert (moved_live / "f").read_bytes() == live_bytes
    assert (moved_stage / "0" / "original-link").is_symlink()
    with RestoreSafetySwitchedReader.open(path, REPO) as reader:
        assert reader.inspect_committed(SPACE, KEY) == result
        with pytest.raises(StoreError):
            reader.verify_materialized(SPACE, KEY)


@pytest.mark.parametrize("choice", ("neither", "safety", "recovery"))
def test_selects_exact_source_occurrence_or_safety_with_exhausted_allocator(
    tmp_path,
    probe,
    choice,
):
    path, live, staging = (tmp_path / name for name in ("store", "live", "provision"))
    live.mkdir(mode=0o700)
    staging.mkdir(mode=0o700)
    with RestoreSafetySwitchedStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        attachment = store.attach(
            SPACE,
            parent=live,
            staging=staging,
            leaf=b"report",
            key=b"attach",
            token=prepared.AttachmentToken(b"t" * 16),
        )
        older = prepared.plans.save(store, b"baseline", b"earlier matching occurrence")
        target = prepared.plans.save(store, b"different target", b"original target")
        source = prepared.plans.save(store, b"baseline", b"current")
        assert source.snapshot == older.snapshot and source.capture != older.capture
        committed.set_space_counter(
            path, "next_seq", None if choice == "neither" else MAX_SEQUENCE - 1
        )
        store.record_plan(
            expected=store.workspace(SPACE),
            attachment=attachment,
            target=target.capture,
            target_state=target.snapshot,
            key=KEY,
        )
        store.start_operation(SPACE, key=KEY)
        file = live / "report" / "f"
        original = b"safety copy" if choice == "safety" else b"baseline"
        file.write_bytes(original)
        store.retain_state(
            SPACE, key=KEY, capture_key=prepared.CHECKPOINT, expected_serial=0
        )
        before = prepared.prepare(store, prepared.stage(store))
        file.write_bytes(b"force a pause")
        store.cancel_restore(SPACE, key=KEY, expected_serial=1)
        file.write_bytes(b"recovery copy" if choice == "recovery" else original)
        plan = safety.prepare(store, 2)
        recovery.begin(store, plan.draft)
        ready = store.publish_safety_stage(SPACE, key=KEY, expected_serial=3)
        result = finish_moves(store, ready)
        state = store.workspace(SPACE)
        assert state.next_sequence is None
        serial = result.operation.progress.serial
        published = switch(store, serial)
        receipt = published.receipt
        assert receipt.target.snapshot == plan.intent.result
        if choice == "safety":
            assert receipt.recovery is None and receipt.safety == receipt.target
            assert (
                receipt.safety.identity.sequence
                == before.reserved_sequence
                == MAX_SEQUENCE - 1
            )
            assert receipt.safety.parent == source.capture
        else:
            assert receipt.safety is None and receipt.target.identity == source.capture
            if choice == "recovery":
                assert receipt.recovery.parent == source.capture
                assert (
                    receipt.recovery.identity.sequence
                    == ready.reserved_sequence
                    == MAX_SEQUENCE - 1
                )
            else:
                assert receipt.recovery is None
        assert store.workspace(SPACE).next_sequence is None
        assert store.workspace(SPACE).version == state.version + 1
        with RestoreSafetySwitchedReader.open(path, REPO) as reader:
            assert len(reader.history(SPACE)) == (3 if choice == "neither" else 4)
            assert reader.inspect_committed(SPACE, KEY) == published
        assert switch(store, serial) == published


def test_only_latest_generation_publishes_its_reserved_recovery_save(armed):
    store, path, work, _, abandoned = armed
    store.pause_recovery(SPACE, key=KEY, expected_serial=6)
    (work / "unexpected").write_bytes(b"updated work for confirmed recovery")
    plan = safety.prepare(store, 7)
    recovery.begin(store, plan.draft)
    ready = store.publish_safety_stage(SPACE, key=KEY, expected_serial=8)
    proof = finish_moves(store, ready)
    result = switch(store, proof.operation.progress.serial)
    assert result.operation.progress.phase is OperationPhase.COMMITTED
    assert result.receipt.recovery.snapshot == plan.draft.observed_state
    assert result.receipt.recovery.identity.sequence == ready.reserved_sequence
    with RestoreSafetySwitchedReader.open(path, REPO) as reader:
        assert abandoned.reserved_sequence not in {
            save.identity.sequence for save in reader.history(SPACE)
        }
        assert reader.inspect_safety_ready(SPACE, KEY, 5) == abandoned
        assert (
            reader.read_snapshot(result.receipt.recovery.identity, max_file_bytes=100)[
                b"unexpected",
            ].data
            == b"updated work for confirmed recovery"
        )


@pytest.mark.parametrize("blocked", ("space", "evidence"))
def test_switch_pause_publishes_nothing_and_resumes_under_original_key(
    verified, blocked
):
    store, path, _, _, ready, proof = verified
    initial = store.workspace(SPACE)
    if blocked == "space":
        committed.set_space_counter(path, "version", initial.version + 1)
    else:
        member = path / "objects" / proof.proof.retained_state.hex()
        parked = path.parent / "missing retained snapshot held aside"
        member.rename(parked)
    paused = switch(store)
    assert paused.receipt is None
    reason = "space-changed" if blocked == "space" else "evidence-unavailable"
    assert paused.operation.progress.projection() == (
        12,
        "recovery-safety-commit-pause",
        "paused",
        reason,
    )
    with RestoreSafetySwitchedReader.open(path, REPO) as reader:
        assert len(reader.history(SPACE)) == 2
        assert reader.inspect_committed(SPACE, KEY) is None
        assert reader.inspect_materialized(SPACE, KEY) == proof
    assert store.workspace(SPACE).cursor == initial.cursor
    assert store.workspace(SPACE).next_sequence == initial.next_sequence
    assert switch(store) == paused
    with pytest.raises((StoreError, ContentError)):
        store.resume_commit(SPACE, key=KEY, expected_serial=12)
    if blocked == "space":
        committed.set_space_counter(path, "version", initial.version)
    else:
        parked.rename(member)
    resumed = store.resume_commit(SPACE, key=KEY, expected_serial=12)
    assert resumed.progress.action is OperationAction.RECOVERY_SAFETY_COMMIT_RESUME
    result = switch(store, 13)
    assert result.receipt.recovery.identity.sequence == ready.reserved_sequence
    assert result.receipt.target.snapshot == proof.proof.state
    assert store.resume_commit(SPACE, key=KEY, expected_serial=12) == resumed
    assert switch(store, 13) == result
    assert switch(store) == paused


def test_sql_demands_exact_reservations_proof_event_and_cursor(verified):
    store, path, _, _, ready, proof = verified
    before = store.workspace(SPACE)
    op = proof.operation.identity.raw
    safety_seq = before.next_sequence - 2
    recover_seq = ready.reserved_sequence
    row = "INSERT INTO restore_safety_committed VALUES(?,?,?,?,?,?,?,?,?,?,?,?)"
    exact = (
        op,
        1,
        12,
        proof.proof.digest,
        SPACE.raw,
        KEY,
        safety_seq,
        proof.proof.state.raw,
        safety_seq,
        recover_seq,
        ready.plan.draft.observed_state.raw,
        before.version + 1,
    )
    with closing(prepared.plans.connect(path)) as db:
        with pytest.raises(sqlite3.IntegrityError, match="exact predecessor"):
            db.execute(
                "INSERT INTO restore_operation_event VALUES(?,12,'recovery-safety-commit','committed',NULL)",
                (op,),
            )
        with pytest.raises(
            sqlite3.IntegrityError, match="consumed restore reservation"
        ):
            db.execute(
                "INSERT INTO save(space,seq,parent,snapshot,safety_operation,safety_role) VALUES(?,?,?,?,?,'recovery')",
                (SPACE.raw, recover_seq, before.cursor.sequence, exact[10], op),
            )
        with pytest.raises(sqlite3.IntegrityError, match="Space advance"):
            db.execute(
                "UPDATE space SET cursor=?,version=version+1 WHERE id=?",
                (safety_seq, SPACE.raw),
            )
        for wrong in (
            (*exact[:3], b"x" * 32, *exact[4:]),
            (*exact[:5], b"foreign key", *exact[6:]),
            (*exact[:6], recover_seq, *exact[7:]),
            (*exact[:8], None, *exact[9:]),
            (*exact[:9], None, *exact[10:]),
            (*exact[:9], recover_seq - 1, *exact[10:]),
            (*exact[:10], proof.proof.state.raw, exact[11]),
        ):
            with pytest.raises(
                sqlite3.IntegrityError, match="exact Materialized proof"
            ):
                db.execute(row, wrong)
        db.execute("BEGIN IMMEDIATE")
        db.execute(row, exact)
        assert db.execute(
            "SELECT count(*) FROM save WHERE safety_operation=?", (op,)
        ).fetchone() == (2,)
        assert db.execute(
            "SELECT cursor FROM space WHERE id=?", (SPACE.raw,)
        ).fetchone() == (safety_seq,)
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
        assert db.execute(
            "SELECT count(*) FROM save WHERE safety_operation=?", (op,)
        ).fetchone() == (0,)
        assert db.execute(
            "SELECT count(*) FROM restore_safety_committed"
        ).fetchone() == (0,)
    assert store.workspace(SPACE) == before
    assert switch(store).receipt is not None
    with closing(prepared.plans.connect(path)) as db:
        for statement in (
            "DELETE FROM restore_safety_committed",
            "UPDATE restore_safety_committed SET recovery_seq=NULL",
            "UPDATE save SET safety_role=NULL WHERE safety_operation IS NOT NULL",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(statement)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


_WORKER = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_safety_switched_store import RestoreSafetySwitchedStore

with RestoreSafetySwitchedStore.open(Path(sys.argv[1]), RepositoryId(b'r'*32)) as store:
    def die(event):
        if event == sys.argv[2]:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    store.commit_restore(WorkspaceId(b'w'*16), key=b'original restore', expected_serial=11)
"""


@pytest.mark.parametrize(
    "cut",
    (
        "restore-safety-switch-before-commit",
        "journal-sync",
        "restore-safety-switch-committed",
    ),
)
def test_interrupted_switch_publishes_both_saves_and_cursor_together(
    verified, tmp_path, probe, cut
):
    store, path, work, earlier, ready, proof = verified
    state = store.workspace(SPACE)
    nodes = [work / "f", earlier / "0" / "original-link", earlier.with_name("1") / "3"]
    inodes = [node.lstat().st_ino for node in nodes]
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "safety-switched.so"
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
            RestoreSafetySwitchedReader.open(path, REPO)
    observed_commit = cut == "restore-safety-switch-committed"
    with RestoreSafetySwitchedStore.open(path, REPO) as reopened:
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute(
                "SELECT count(*) FROM restore_safety_committed"
            ).fetchone() == (int(observed_commit),)
            assert db.execute(
                "SELECT count(*) FROM save WHERE safety_operation IS NOT NULL"
            ).fetchone() == (2 * int(observed_commit),)
        assert reopened.workspace(SPACE).version == state.version + int(observed_commit)
        assert reopened.workspace(SPACE).next_sequence == state.next_sequence
        result = switch(reopened)
        assert result.receipt.recovery.identity.sequence == ready.reserved_sequence
        assert result.receipt.target.snapshot == proof.proof.state
        assert switch(reopened) == result
        assert reopened.workspace(SPACE).cursor == result.receipt.target.identity
    with RestoreSafetySwitchedReader.open(path, REPO) as reader:
        assert reader.inspect_committed(SPACE, KEY) == result
        assert len(reader.history(SPACE)) == 4
    assert [node.lstat().st_ino for node in nodes] == inodes
