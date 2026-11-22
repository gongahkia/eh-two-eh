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
from yeokcham import codec, content
from yeokcham.attachment_control import AttachmentToken
from yeokcham.errors import Code, ContentError
from yeokcham.object_files import StoreError
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_materialized_store import (
    RestoreMaterializedReader,
    RestoreMaterializedStore,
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
    for store, path, work, original, expected, retained, _ in prepared.make_operation(
        tmp_path,
        RestoreMaterializedStore,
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
        yield store, path, work, original, expected, retained, staged


def apply_all(store):
    return tuple(
        store.apply_next(SPACE, key=KEY, expected_serial=serial).pair
        for serial in range(2, 7)
    )


def materialize(store, serial=7):
    return store.materialize_restore(SPACE, key=KEY, expected_serial=serial)


def test_materialized_commits_exact_pairs_target_and_retained_snapshot(operation):
    store, path, work, original, expected, retained, staged = operation
    original_inode = (work / "convert" / "original-link").lstat().st_ino
    pairs = apply_all(store)
    result = materialize(store)
    assert result.operation.progress.phase is OperationPhase.MATERIALIZED
    assert result.operation.progress.serial == 8
    assert result.proof.state == retained.target
    assert tuple(pair.digest for pair in pairs) == result.proof.pair_digests
    assert (result.proof.first_serial, result.proof.last_serial) == (3, 7)
    wire = codec.decode(result.proof.wire)
    assert wire[:8] == [
        4,
        1,
        original.identity.raw,
        0,
        staged.identity.raw,
        3,
        7,
        retained.target.raw,
    ]
    assert wire[-1] == [pair.digest for pair in pairs]
    gen = prepared.generation(path, original)
    assert (gen / "0" / "original-link").lstat().st_ino == original_inode
    assert (gen / "2").read_bytes() == b"unsaved"
    assert (gen / "4" / "only-copy").read_bytes() == b"precious"
    assert store.workspace(SPACE).cursor == expected.cursor
    assert store.workspace(SPACE).version == expected.version
    with RestoreMaterializedReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) == result
        assert reader.verify_materialized(SPACE, KEY) == result
        assert reader.inspect_operation(SPACE, KEY) == result.operation
        kept = content.Verifier(reader._metadata._files.read).snapshot(
            result.proof.retained_state
        )
        assert kept[b"0", b"original-link"].data == b"../f"
        assert kept[b"4", b"only-copy"].data == b"precious"
        assert kept[b"2",].data == b"unsaved"
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute(
            "SELECT ordinal,digest FROM restore_materialized_pair ORDER BY ordinal"
        ).fetchall() == [(pair.ordinal, pair.digest) for pair in pairs]
    assert store.apply_next(SPACE, key=KEY, expected_serial=6).pair == pairs[-1]
    with pytest.raises(StoreError, match="RecoveryRequired"):
        store.apply_next(SPACE, key=KEY, expected_serial=8)

    (work / "later-work").write_bytes(b"later private change")
    assert materialize(store) == result
    with RestoreMaterializedReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) == result
        with pytest.raises(StoreError, match="target"):
            reader.verify_materialized(SPACE, KEY)
    assert (work / "later-work").read_bytes() == b"later private change"


def test_materialized_requires_every_acknowledgment(operation):
    store, path, _, original, _, _, _ = operation
    with pytest.raises(StoreError, match="every action"):
        materialize(store, 2)
    with (
        closing(prepared.plans.connect(path)) as db,
        pytest.raises(sqlite3.IntegrityError),
    ):
        db.execute(
            "INSERT INTO restore_operation_event VALUES(?,3,'materialize-pause','paused','target-unverified')",
            (original.identity.raw,),
        )
    with RestoreMaterializedReader.open(path, REPO) as reader:
        assert (
            reader.inspect_operation(SPACE, KEY).progress.phase
            is OperationPhase.APPLYING
        )
        assert reader.inspect_materialized(SPACE, KEY) is None


@pytest.mark.parametrize(
    "change",
    [
        "extra-live",
        "edited-live",
        "foreign-live",
        "missing-slot",
        "edited-slot",
        "foreign-slot",
        "substituted-descendant",
        "extra-private",
    ],
)
def test_full_verification_refuses_later_changes(operation, change):
    store, path, work, original, expected, _, _ = operation
    apply_all(store)
    gen = prepared.generation(path, original)
    if change == "extra-live":
        (work / "later").write_bytes(b"unrelated live work")
    elif change == "edited-live":
        (work / "f").write_bytes(b"changed after acknowledgment")
    elif change == "foreign-live":
        installed = work / "f"
        installed.rename(path.parent / "saved-installed")
        installed.write_bytes(b"target executable")
        installed.chmod(0o700)
    elif change == "missing-slot":
        (gen / "2").rename(path.parent / "relocated-original")
    elif change == "edited-slot":
        (gen / "2").write_bytes(b"retained edit")
    elif change == "foreign-slot":
        (gen / "2").rename(path.parent / "saved-original")
        (gen / "2").write_bytes(b"unsaved")
    elif change == "substituted-descendant":
        old = gen / "0" / "original-link"
        old.rename(path.parent / "saved-link")
        old.symlink_to("../f")
    else:
        (gen / ".git").write_bytes(b"foreign slot must be visible")

    result = materialize(store)
    assert result.operation.progress.phase is OperationPhase.PAUSED
    assert result.operation.progress.reason == (
        "target-unverified" if change.endswith("-live") else "retention-unverified"
    )
    assert result.proof is None
    assert store.workspace(SPACE).cursor == expected.cursor
    assert (gen / "4" / "only-copy").read_bytes() == b"precious"
    assert materialize(store) == result
    with RestoreMaterializedReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) is None
        assert (
            reader.inspect_recovery(SPACE, KEY).blocker
            == result.operation.progress.reason
        )


def test_exact_physical_result_still_requires_the_last_acknowledgment(
    operation, monkeypatch
):
    store, path, work, original, _, _, _ = operation
    for serial in range(2, 6):
        assert store.apply_next(SPACE, key=KEY, expected_serial=serial).pair is not None

    def interrupt(name):
        if name == "restore-action-renamed":
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(store._metadata, "_event", interrupt)
        with pytest.raises(KeyboardInterrupt):
            store.apply_next(SPACE, key=KEY, expected_serial=6)
    assert not (work / "remove").exists()
    assert (
        prepared.generation(path, original) / "4" / "only-copy"
    ).read_bytes() == b"precious"
    with pytest.raises(StoreError, match="every action"):
        materialize(store, 6)
    assert store.apply_next(SPACE, key=KEY, expected_serial=6).pair.ordinal == 4
    assert materialize(store).proof is not None


def test_missing_intermediate_state_pauses_then_resumes_under_original_key(operation):
    store, path, _, original, _, retained, _ = operation
    pairs = apply_all(store)
    assert pairs[0].state not in (retained.working, retained.baseline, retained.target)
    member = path / "objects" / pairs[0].state.hex()
    backup = path.parent / "kept-state-object"
    member.rename(backup)
    paused = materialize(store)
    assert paused.operation.progress.reason == "evidence-unavailable"
    assert paused.proof is None
    with pytest.raises(ContentError) as refusal:
        store.resume_materialization(SPACE, key=KEY, expected_serial=8)
    assert refusal.value.code is Code.UNAVAILABLE
    backup.rename(member)
    resumed = store.resume_materialization(SPACE, key=KEY, expected_serial=8)
    assert resumed.progress.phase is OperationPhase.APPLYING
    assert resumed.progress.serial == 9
    assert store.resume_materialization(SPACE, key=KEY, expected_serial=8) == resumed
    finished = materialize(store, 9)
    assert finished.operation.progress.serial == 10
    assert (finished.proof.first_serial, finished.proof.last_serial) == (3, 7)
    assert materialize(store) == paused
    assert (prepared.generation(path, original) / "2").read_bytes() == b"unsaved"


def test_zero_action_plan_still_requires_a_fresh_target_and_empty_stage(tmp_path):
    path, live, stage = (tmp_path / name for name in ("store", "live", "provision"))
    live.mkdir(mode=0o700)
    stage.mkdir(mode=0o700)
    with RestoreMaterializedStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        attachment = store.attach(
            SPACE,
            parent=live,
            staging=stage,
            leaf=b"report",
            key=b"attach",
            token=AttachmentToken(b"t" * 16),
        )
        target = prepared.plans.save(store, b"exact", b"selected")
        work = live / "report"
        (work / "f").write_bytes(b"exact")
        store.record_plan(
            expected=store.workspace(SPACE),
            attachment=attachment,
            target=target.capture,
            target_state=target.snapshot,
            key=KEY,
        )
        op = store.start_operation(SPACE, key=KEY)
        store.retain_state(SPACE, key=KEY, capture_key=CHECKPOINT, expected_serial=0)
        staged = prepared.stage(store)
        assert staged.actions == ()
        prepared.prepare(store, staged)
        store.begin_applying(
            SPACE,
            key=KEY,
            expected_serial=1,
            confirmation=RestoreConfirmation(
                op.identity, staged.identity, staged.nonce
            ),
        )
        gen = prepared.generation(path, op)
        occupied = gen / "unexpected"
        occupied.write_bytes(b"keep this")
        assert materialize(store, 2).operation.progress.reason == "retention-unverified"
        occupied.rename(tmp_path / "kept-slot")
        later = work / "later"
        later.write_bytes(b"preserve this too")
        with pytest.raises(StoreError, match="target"):
            store.resume_materialization(SPACE, key=KEY, expected_serial=3)
        later.rename(tmp_path / "kept-work")
        store.resume_materialization(SPACE, key=KEY, expected_serial=3)
        finished = materialize(store, 4)
        assert finished.proof.state == target.snapshot
        assert (
            finished.proof.first_serial,
            finished.proof.last_serial,
            finished.proof.pair_digests,
        ) == (4, 4, ())
        assert (tmp_path / "kept-slot").read_bytes() == b"keep this"
        assert (tmp_path / "kept-work").read_bytes() == b"preserve this too"


@pytest.mark.parametrize("side", ["retention", "target"])
def test_change_after_sync_refuses_the_materialized_event(operation, monkeypatch, side):
    store, path, work, original, _, _, _ = operation
    apply_all(store)
    changed = (
        work / "f" if side == "target" else prepared.generation(path, original) / "2"
    )

    def change(name):
        if name == "restore-materialized-synced":
            changed.write_bytes(b"last moment edit")

    monkeypatch.setattr(store._metadata, "_event", change)
    result = materialize(store)
    assert result.operation.progress.reason == f"{side}-unverified"
    assert result.proof is None
    assert changed.read_bytes() == b"last moment edit"


def test_retained_sync_failure_does_not_commit_a_materialized_proof(
    operation, monkeypatch
):
    store, path, _, original, _, _, _ = operation
    apply_all(store)
    slot = prepared.generation(path, original) / "2"
    real_sync = os.fsync

    def fail(fd):
        if os.readlink(f"/proc/self/fd/{fd}") == str(slot):
            raise OSError(errno.EIO, "injected retained file sync error")
        return real_sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail)
        paused = materialize(store)
    assert paused.operation.progress.reason == "durability-unverified"
    assert paused.proof is None
    assert slot.read_bytes() == b"unsaved"
    with RestoreMaterializedReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) is None
    store.resume_materialization(SPACE, key=KEY, expected_serial=8)
    assert materialize(store, 9).proof is not None


def test_sql_needs_exact_pair_references_and_immutable_materialized_ack(operation):
    store, path, _, original, _, retained, staged = operation
    pairs = apply_all(store)
    with closing(prepared.plans.connect(path)) as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO restore_operation_event VALUES(?,8,'materialize','materialized',NULL)",
                (original.identity.raw,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO restore_materialized_pair VALUES(?,0,?)",
                (original.identity.raw, pairs[1].digest),
            )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO restore_materialized VALUES(?,8,?,?,zeroblob(32),zeroblob(32),zeroblob(32),x'01',3,7)",
                (original.identity.raw, staged.identity.raw, retained.target.raw),
            )
    assert materialize(store).proof is not None
    with closing(prepared.plans.connect(path)) as db:
        for statement in (
            "DELETE FROM restore_materialized",
            "DELETE FROM restore_materialized_pair",
            "UPDATE restore_materialized SET state=zeroblob(32)",
            "UPDATE restore_materialized_pair SET digest=zeroblob(32)",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(statement)


@pytest.mark.parametrize(
    "cut",
    ["restore-materialized-synced", "journal-sync", "restore-materialized-committed"],
)
def test_materialized_interruption_resolves_the_original_serial(
    operation, tmp_path, probe, cut
):
    store, path, work, original, expected, _, _ = operation
    apply_all(store)
    slot = prepared.generation(path, original) / "2"
    baseline = (slot.stat().st_ino, (work / "f").stat().st_ino)
    worker = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_materialized_store import RestoreMaterializedStore
with RestoreMaterializedStore.open(Path(sys.argv[1]), RepositoryId(b'r'*32)) as store:
    def die(event):
        if event == sys.argv[2]:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    store.materialize_restore(WorkspaceId(b'w'*16), key=b'original restore', expected_serial=7)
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
            RestoreMaterializedReader.open(path, REPO)
    with RestoreMaterializedStore.open(path, REPO) as reopened:
        with closing(prepared.plans.connect(path)) as db:
            committed = db.execute("SELECT serial FROM restore_materialized").fetchall()
            assert committed == (
                [(8,)] if cut == "restore-materialized-committed" else []
            )
        finished = materialize(reopened)
        assert finished.proof is not None
        assert materialize(reopened) == finished
        assert reopened.workspace(SPACE).cursor == expected.cursor
    assert (slot.stat().st_ino, (work / "f").stat().st_ino) == baseline
    assert slot.read_bytes() == b"unsaved"
    with RestoreMaterializedReader.open(path, REPO) as reader:
        assert reader.verify_materialized(SPACE, KEY) == finished
