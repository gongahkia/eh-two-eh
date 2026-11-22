"""Verify whole Safety States, all acknowledged moves, and retained originals."""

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
import test_restore_safety_action_store as first
import test_restore_safety_moves_store as moves
import test_restore_safety_store as safety
from yeokcham import codec
from yeokcham.errors import ContentError
from yeokcham.object_files import StoreError
from yeokcham.restore_operation_progress import OperationAction, OperationPhase
from yeokcham.restore_safety_materialized_store import (
    RestoreSafetyMaterializedReader,
    RestoreSafetyMaterializedStore,
)

REPO, SPACE, KEY = first.REPO, first.SPACE, first.KEY
probe = prepared.probe


@pytest.fixture
def ready(tmp_path):
    yield from first.make_ready(
        tmp_path,
        writer=RestoreSafetyMaterializedStore,
        edit=moves.prepare_multiple,
    )


@pytest.fixture
def moved(ready):
    store, path, work, earlier, ready = ready
    results = [moves.apply(store, serial) for serial in range(6, 10)]
    return store, path, work, earlier, ready, results


def materialize(store, serial=10, key=KEY):
    return store.materialize_restore(SPACE, key=key, expected_serial=serial)


def test_materialized_binds_full_safety_and_all_immutable_pairs(moved):
    store, path, work, earlier, ready, receipts = moved
    initial = store.workspace(SPACE)
    stage = earlier.with_name("1")
    retained = [stage / "0", stage / "1", stage / "3", earlier / "0" / "original-link"]
    inodes = [node.lstat().st_ino for node in retained]
    with RestoreSafetyMaterializedReader.open(path, REPO) as reader:
        history = reader.history(SPACE)
        assert reader.inspect_materialized(SPACE, KEY) is None
    with pytest.raises(StoreError):
        materialize(store, key=b"unknown key")
    with pytest.raises(StoreError, match="different transition"):
        materialize(store, 9)
    result = materialize(store)
    assert result.operation.progress.projection() == (
        11,
        "recovery-safety-materialize",
        "materialized",
        None,
    )
    assert result.operation.identity == ready.operation.identity
    proof = result.proof
    assert proof is not None and proof.state == ready.plan.intent.result
    assert proof.pair_digests == tuple(receipt.pair.digest for receipt in receipts)
    control = codec.decode(proof.wire)
    assert control[2:8] == [
        ready.operation.identity.raw,
        1,
        ready.plan.intent.identity.raw,
        7,
        10,
        proof.state.raw,
    ]
    assert control[-1] == list(proof.pair_digests)
    assert store.workspace(SPACE) == initial
    assert [node.lstat().st_ino for node in retained] == inodes
    assert (work / "convert" / "original-link").is_symlink()
    assert (work / "remove" / "only-copy").read_bytes() == b"precious"
    with RestoreSafetyMaterializedReader.open(path, REPO) as reader:
        assert reader.verify_materialized(SPACE, KEY) == result
        assert reader.inspect_materialized(SPACE, KEY) == result
        assert reader.history(SPACE) == history
        tree = reader._metadata._tree(proof.retained_state, max_file_bytes=100)
        assert {name[0]: entry.data for name, entry in tree.items()} == {
            b"0": b"directory becomes file",
            b"1": b"unexpected edit to a known file",
            b"3": b"keep me",
        }
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute(
            "SELECT ordinal,digest FROM restore_safety_materialized_pair ORDER BY ordinal"
        ).fetchall() == list(enumerate(proof.pair_digests))
        assert ("retained", proof.retained_state.raw) in db.execute(
            "SELECT role,root FROM restore_operation_root"
        ).fetchall()
        assert db.execute("SELECT operation FROM restore_active_owner").fetchall() == [
            (result.operation.identity.raw,)
        ]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"hold the Space", b"ordinary")
    (work / "after-materialized").write_bytes(b"later work")
    assert materialize(store) == result
    with RestoreSafetyMaterializedReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) == result
        with pytest.raises(StoreError, match="whole attached State"):
            reader.verify_materialized(SPACE, KEY)
    assert moves.apply(store, 7) == receipts[1]


def test_materialized_requires_every_action_before_it_attempts_verification(ready):
    store, path, _, _, _ = ready
    with pytest.raises(StoreError, match="requires every action"):
        materialize(store, 6)
    acknowledgment = moves.apply(store)
    with pytest.raises(StoreError, match="requires every action"):
        materialize(store, 7)
    with RestoreSafetyMaterializedReader.open(path, REPO) as reader:
        assert reader.inspect_operation(SPACE, KEY) == acknowledgment.operation
        assert reader.inspect_materialized(SPACE, KEY) is None


def test_zero_action_materialized_requires_fresh_survey(tmp_path, probe):
    for store, path, work, _, _, _, _ in prepared.make_operation(
        tmp_path, RestoreSafetyMaterializedStore
    ):
        prepared.prepare(store, prepared.stage(store))
        temporary = work / "temporary"
        temporary.write_bytes(b"pause before applying")
        store.cancel_restore(SPACE, key=KEY, expected_serial=1)
        temporary.unlink()
        plan = safety.prepare(store, 2)
        assert not plan.intent.actions
        recovery.begin(store, plan.draft)
        store.publish_safety_stage(SPACE, key=KEY, expected_serial=3)
        temporary.write_bytes(b"edit after zero-action publication")
        paused = materialize(store, 4)
        assert (
            paused.proof is None
            and paused.operation.progress.reason.value == "target-unverified"
        )
        temporary.unlink()
        resumed = store.resume_materialization(SPACE, key=KEY, expected_serial=5)
        result = materialize(store, resumed.progress.serial)
        assert result.proof.state == plan.intent.result
        assert (
            result.proof.first_serial,
            result.proof.last_serial,
            result.proof.pair_digests,
        ) == (6, 6, ())
        assert materialize(store, 4) == paused
        with RestoreSafetyMaterializedReader.open(path, REPO) as reader:
            assert reader.verify_materialized(SPACE, KEY) == result
            assert (
                reader._metadata._tree(result.proof.retained_state, max_file_bytes=0)
                == {}
            )


@pytest.mark.parametrize(
    ("edit", "reason"),
    (
        ("retained substitute", "retention-unverified"),
        ("retained mode", "retention-unverified"),
        ("extra numbered slot", "retention-unverified"),
        ("earlier original", "retention-unverified"),
        ("live substitute", "target-unverified"),
        ("live bytes", "target-unverified"),
    ),
)
def test_native_materialized_refuses_drift_and_keeps_exact_owner(moved, edit, reason):
    store, path, work, earlier, ready, _ = moved
    numbered = earlier.with_name("1")
    kept = numbered / "0"
    if edit == "retained substitute":
        parked = numbered.parent / "real retained file"
        inode = kept.lstat().st_ino
        kept.rename(parked)
        kept.write_bytes(parked.read_bytes())
    elif edit == "retained mode":
        kept.chmod(0o640)
    elif edit == "extra numbered slot":
        (numbered / "unexpected").write_bytes(b"keep foreign bytes")
    elif edit == "earlier original":
        (earlier / "0" / "new material").write_bytes(b"addition to older stage")
    elif edit == "live substitute":
        link = work / "convert" / "original-link"
        link.rename(work.parent / "actual symlink")
        link.symlink_to("../f")
    else:
        (work / "untouched").write_bytes(b"working edit")
    paused = materialize(store)
    assert paused.proof is None
    assert paused.operation.progress.projection() == (
        11,
        "recovery-safety-materialize-pause",
        "paused",
        reason,
    )
    assert materialize(store) == paused
    with pytest.raises(StoreError):
        store.resume_materialization(SPACE, key=KEY, expected_serial=11)
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"still locked", b"save")
    with RestoreSafetyMaterializedReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) is None
        assert reader.inspect_safety_ready(SPACE, KEY, 5) == ready
    if edit == "retained substitute":
        foreign = numbered.parent / "replacement kept aside"
        kept.rename(foreign)
        parked.rename(kept)
        resumed = store.resume_materialization(SPACE, key=KEY, expected_serial=11)
        assert (
            resumed.progress.action
            is OperationAction.RECOVERY_SAFETY_MATERIALIZE_RESUME
        )
        assert (
            materialize(store, 12).operation.progress.phase
            is OperationPhase.MATERIALIZED
        )
        assert (
            store.resume_materialization(SPACE, key=KEY, expected_serial=11) == resumed
        )
        assert materialize(store) == paused
        assert kept.lstat().st_ino == inode
        assert foreign.read_bytes() == kept.read_bytes()


@pytest.mark.parametrize("side", ("live", "numbered", "earlier"))
def test_change_after_sync_prevents_materialized(moved, monkeypatch, side):
    store, _, work, earlier, _, _ = moved
    changed = {
        "live": work / "f",
        "numbered": earlier.with_name("1") / "0",
        "earlier": earlier / "0" / "late addition",
    }[side]

    def change(event):
        if event == "restore-materialized-synced":
            changed.write_bytes(b"late work after the sync")

    monkeypatch.setattr(store._metadata, "_event", change)
    paused = materialize(store)
    assert paused.proof is None
    assert paused.operation.progress.reason.value == (
        "target-unverified" if side == "live" else "retention-unverified"
    )
    assert changed.read_bytes() == b"late work after the sync"


def test_failed_numbered_original_sync_pauses_and_can_resume(moved, monkeypatch):
    store, path, _, earlier, _, _ = moved
    slot = earlier.with_name("1") / "1"
    inode = slot.lstat().st_ino
    sync = os.fsync

    def fail(fd):
        if os.readlink(f"/proc/self/fd/{fd}") == str(slot):
            raise OSError(errno.EIO, "fixture retained original fsync failure")
        return sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail)
        paused = materialize(store)
    assert paused.proof is None
    assert paused.operation.progress.reason.value == "durability-unverified"
    with RestoreSafetyMaterializedReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) is None
    resumed = store.resume_materialization(SPACE, key=KEY, expected_serial=11)
    result = materialize(store, resumed.progress.serial)
    assert result.proof is not None
    assert (result.proof.first_serial, result.proof.last_serial) == (7, 10)
    assert slot.lstat().st_ino == inode


@pytest.mark.parametrize("kind", ("intermediate live State", "first stage checkpoint"))
def test_materialized_verifies_earliest_pair_evidence(moved, kind):
    store, path, _, _, _, receipts = moved
    if kind == "intermediate live State":
        identity = receipts[0].pair.state.hex()
    else:
        with closing(prepared.plans.connect(path)) as db:
            identity = (
                db.execute(
                    "SELECT stage_observation FROM restore_safety_pair WHERE ordinal=0"
                )
                .fetchone()[0]
                .hex()
            )
    member = path / "objects" / identity
    held = path.parent / "missing pair object held aside"
    member.rename(held)
    paused = materialize(store)
    assert (
        paused.proof is None
        and paused.operation.progress.reason.value == "evidence-unavailable"
    )
    with pytest.raises(ContentError):
        store.resume_materialization(SPACE, key=KEY, expected_serial=11)
    held.rename(member)
    resumed = store.resume_materialization(SPACE, key=KEY, expected_serial=11)
    assert materialize(store, resumed.progress.serial).proof is not None


def test_sql_binds_complete_coverage_to_the_safety_materialized_event(moved):
    store, path, _, _, ready, receipts = moved
    op = ready.operation.identity.raw
    event = "INSERT INTO restore_operation_event VALUES(?,11,'recovery-safety-materialize','materialized',NULL)"
    link = "INSERT INTO restore_safety_materialized_pair VALUES(?,1,?,?)"
    row = "INSERT INTO restore_safety_materialized VALUES(?,1,11,?,?,?,?,?,?,?,?)"
    projection = (
        op,
        ready.plan.intent.identity.raw,
        ready.plan.intent.result.raw,
        b"r" * 32,
        b"o" * 32,
        b"d" * 32,
        b"wire",
        7,
        10,
    )
    with closing(prepared.plans.connect(path)) as db:
        with pytest.raises(sqlite3.IntegrityError, match="exact predecessor"):
            db.execute(event, (op,))
        with pytest.raises(sqlite3.IntegrityError, match="exact ordinal and digest"):
            db.execute(link, (op, 0, receipts[1].pair.digest))
        with pytest.raises(sqlite3.IntegrityError, match="all acknowledged pairs"):
            db.execute(row, projection)
        db.execute("BEGIN IMMEDIATE")
        db.executemany(
            link, ((op, result.pair.ordinal, result.pair.digest) for result in receipts)
        )
        with pytest.raises(sqlite3.IntegrityError, match="exact confirmed State"):
            db.execute(row, (*projection[:-2], 8, 10))
        db.execute(row, projection)
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
    assert materialize(store).proof is not None
    with closing(prepared.plans.connect(path)) as db:
        for statement in (
            "DELETE FROM restore_safety_materialized",
            "UPDATE restore_safety_materialized_pair SET digest=zeroblob(32)",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="Safety Materialized"):
                db.execute(statement)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


_WORKER = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_safety_materialized_store import RestoreSafetyMaterializedStore

path, cut = Path(sys.argv[1]), sys.argv[2]
with RestoreSafetyMaterializedStore.open(path, RepositoryId(b'r'*32)) as store:
    def die(event):
        if event == cut:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    store.materialize_restore(WorkspaceId(b'w'*16), key=b'original restore', expected_serial=10)
"""


@pytest.mark.parametrize(
    "cut",
    (
        "restore-materialized-synced",
        "restore-safety-materialized-before-commit",
        "journal-sync",
        "restore-safety-materialized-committed",
    ),
)
def test_interrupted_materialized_retries_original_key_and_serial(
    moved, tmp_path, probe, cut
):
    _, path, work, earlier, ready, _ = moved
    stage = earlier.with_name("1")
    nodes = (work / "f", stage / "1", stage / "3", earlier / "0" / "original-link")
    inodes = [node.lstat().st_ino for node in nodes]
    with RestoreSafetyMaterializedReader.open(path, REPO) as reader:
        initial = reader.workspace(SPACE)
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "safety-materialized.so"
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
            RestoreSafetyMaterializedReader.open(path, REPO)
    committed = cut == "restore-safety-materialized-committed"
    with RestoreSafetyMaterializedStore.open(path, REPO) as reopened:
        with closing(prepared.plans.connect(path)) as db:
            assert db.execute(
                "SELECT count(*) FROM restore_safety_materialized"
            ).fetchone() == (int(committed),)
            assert db.execute(
                "SELECT count(*) FROM restore_safety_materialized_pair"
            ).fetchone() == (len(ready.plan.intent.actions) if committed else 0,)
        result = materialize(reopened)
        assert (
            result.proof is not None and result.proof.state == ready.plan.intent.result
        )
        assert materialize(reopened) == result
        assert reopened.workspace(SPACE) == initial
    with RestoreSafetyMaterializedReader.open(path, REPO) as reader:
        assert reader.verify_materialized(SPACE, KEY) == result
    assert [node.lstat().st_ino for node in nodes] == inodes
    assert (stage / "3").read_bytes() == b"keep me"
