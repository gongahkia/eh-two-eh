import importlib
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
import test_restore_operation_store as operations
import test_restore_plan_store as plans
from yeokcham import content
from yeokcham.attachment_control import AttachmentToken
from yeokcham.errors import Code, ContentError
from yeokcham.object_files import StoreError
from yeokcham.restore_operation_store import RestoreOperationReader
from yeokcham.restore_retention_store import (
    RestoreRetentionReader,
    RestoreRetentionStore,
    RetainedRole,
)

REPO, SPACE, KEY = operations.REPO, operations.SPACE, operations.KEY
probe = operations.probe


@pytest.fixture
def operation(tmp_path):
    path, work, stage = (tmp_path / part for part in ("store", "work", "stage"))
    work.mkdir(mode=0o700)
    stage.mkdir(mode=0o700)
    with RestoreRetentionStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        attachment = store.attach(
            SPACE,
            parent=work,
            staging=stage,
            leaf=b"report",
            key=b"attach",
            token=AttachmentToken(os.urandom(16)),
        )
        target = plans.save(store, b"old target", b"earlier")
        plans.save(store, b"last saved", b"current")
        store.record_plan(
            expected=store.workspace(SPACE),
            attachment=attachment,
            target=target.capture,
            target_state=target.snapshot,
            key=KEY,
        )
        started = store.start_operation(SPACE, key=KEY)
        yield store, path, work / "report", started


def capture(store, capture_key=b"first", serial=0):
    return store.retain_state(
        SPACE, key=KEY, capture_key=capture_key, expected_serial=serial
    )


def test_retains_exact_work_and_retrieves_displaced_bytes_after_the_root_moves(
    operation,
):
    store, path, work, original = operation
    (work / "f").write_bytes(b"current unsaved work")
    (work / "notes").mkdir()
    (work / "notes" / "note").write_bytes(b"only working copy")
    (work / "notes" / "note").chmod(0o755)
    (work / "link").symlink_to("notes/note")
    state = store.workspace(SPACE)
    first = capture(store)
    assert first.operation == original.identity and first.serial == 0
    assert first.baseline == original.plan.intent.source_state
    assert first.target == original.plan.intent.target_state
    assert first.working not in (first.baseline, first.target)
    assert store.workspace(SPACE) == state
    assert (work / "notes" / "note").read_bytes() == b"only working copy"
    work.rename(work.with_name("moved"))

    with RestoreRetentionStore.open(path, REPO) as writer:
        assert capture(writer) == first
    with RestoreRetentionReader.open(path, REPO) as reader:
        assert reader.inspect_operation(SPACE, KEY) == original
        assert reader.inspect_retention(SPACE, KEY, b"first") == first
        assert reader.displaced_paths(SPACE, KEY, b"first") == (
            (b"f",),
            (b"link",),
            (b"notes",),
            (b"notes", b"note"),
        )
        current = reader.read_retained_state(
            SPACE, KEY, b"first", RetainedRole.WORKING, max_file_bytes=100
        )
        assert current[b"f",].data == b"current unsaved work"
        assert current[b"notes", b"note"].data == b"only working copy"
        assert current[b"notes", b"note"].mode is content.Mode.EXECUTABLE
        assert current[b"link",].mode is content.Mode.SYMLINK
        assert current[b"link",].data == b"notes/note"
        target = reader.read_retained_state(
            SPACE, KEY, b"first", RetainedRole.TARGET, max_file_bytes=100
        )
        assert target[b"f",].data == b"old target"
        baseline = reader.read_retained_state(
            SPACE, KEY, b"first", RetainedRole.BASELINE, max_file_bytes=100
        )
        assert baseline[b"f",].data == b"last saved"


def test_append_only_checkpoints_preserve_earlier_work_through_pause_and_retry(
    operation,
):
    store, path, work, _ = operation
    (work / "f").write_bytes(b"original work")
    first = capture(store)
    store.pause_operation(SPACE, key=KEY, expected_serial=0)
    (work / "f").write_bytes(b"updated after pause")
    second = capture(store, b"second", 1)
    with pytest.raises(StoreError, match="RequestMismatch"):
        capture(store, b"first", 1)
    with pytest.raises(StoreError, match="Stale"):
        capture(store, b"stale")
    assert first.working != second.working
    store.retry_operation(SPACE, key=KEY, expected_serial=1)
    assert capture(store) == first
    assert capture(store, b"second", 1) == second
    with RestoreRetentionReader.open(path, REPO) as reader:
        assert reader.retention_history(SPACE, KEY, limit=1) == (first,)
        assert reader.retention_history(SPACE, KEY, after=b"first") == (second,)
        for key, body in (
            (b"first", b"original work"),
            (b"second", b"updated after pause"),
        ):
            tree = reader.read_retained_state(
                SPACE, KEY, key, RetainedRole.WORKING, max_file_bytes=100
            )
            assert tree[b"f",].data == body


def test_refuses_missing_target_or_changed_placement_without_publishing_pin(operation):
    store, path, work, original = operation
    (work / "f").write_bytes(b"keep working copy")
    target = path / "objects" / original.plan.intent.target_state.hex()
    backup = path.parent / "backup-object"
    target.rename(backup)
    with pytest.raises(ContentError) as missing:
        capture(store)
    assert missing.value.code is Code.UNAVAILABLE
    backup.rename(target)
    moved = work.with_name("moved")
    work.rename(moved)
    with pytest.raises(StoreError, match="RecoveryRequired"):
        capture(store)
    with RestoreRetentionReader.open(path, REPO) as reader:
        assert reader.retention_history(SPACE, KEY) == ()
    assert (moved / "f").read_bytes() == b"keep working copy"


def test_stale_plan_can_retain_current_work_without_making_it_executable(operation):
    store, path, work, original = operation
    (work / "f").write_bytes(b"more work")
    plans.save(store, b"newer save", b"later")
    cursor = store.workspace(SPACE)
    record = capture(store)
    assert record.baseline == original.plan.intent.source_state
    assert store.workspace(SPACE) == cursor
    with RestoreRetentionReader.open(path, REPO) as reader:
        recovery = reader.inspect_recovery(SPACE, KEY)
        assert recovery is not None and recovery.blocker == "space-changed"
        assert recovery.operation == original
        tree = reader.read_retained_state(
            SPACE, KEY, b"first", RetainedRole.WORKING, max_file_bytes=100
        )
        assert tree[b"f",].data == b"more work"


def test_sql_requires_owner_current_serial_and_exact_historical_roots(operation):
    store, path, _, _ = operation
    record = capture(store)
    with pytest.raises(StoreError, match="InvalidStore"):
        RestoreOperationReader.open(path, REPO)
    with closing(plans.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        for statement in (
            "UPDATE restore_retention SET working=zeroblob(32)",
            "DELETE FROM restore_retention",
            "INSERT OR REPLACE INTO restore_retention SELECT * FROM restore_retention",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(statement)
        bad_insert = "INSERT INTO restore_retention VALUES(?,?,?,?,?,?)"
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                bad_insert,
                (
                    record.operation.raw,
                    b"wrong",
                    0,
                    record.target.raw,
                    record.baseline.raw,
                    record.working.raw,
                ),
            )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                bad_insert,
                (
                    record.operation.raw,
                    b"future",
                    1,
                    record.baseline.raw,
                    record.target.raw,
                    record.working.raw,
                ),
            )


@pytest.mark.parametrize("committed", [False, True], ids=["journal-sync", "lost-reply"])
def test_commit_interruption_preserves_prior_work_and_reopens_original_keys(
    operation, tmp_path, probe, committed
):
    store, path, work, _ = operation
    (work / "f").write_bytes(b"kept first")
    first = capture(store)
    store.pause_operation(SPACE, key=KEY, expected_serial=0)
    (work / "f").write_bytes(b"kept second")
    shim = tmp_path / "fault.so"
    env = os.environ.copy()
    if not committed:
        importlib.import_module("persistent_attachment_boundaries").compile_faults(shim)
        env.update(
            LD_PRELOAD=str(shim),
            M1B1_FAULT_FILE=str(path / "metadata.sqlite3-journal"),
            M1B1_FAULT_MODE="kill-sync",
        )
    worker = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId,WorkspaceId
from yeokcham.restore_retention_store import RestoreRetentionStore
with RestoreRetentionStore.open(Path(sys.argv[1]),RepositoryId(b'r'*32)) as store:
    def die_after_commit(event):
        if event == "restore-retention-committed":
            os.kill(os.getpid(), signal.SIGKILL)
    if sys.argv[2] == "True":
        store._metadata._event = die_after_commit
    store.retain_state(WorkspaceId(b'w'*16),key=b'original restore key',
                       capture_key=b'second',expected_serial=1)
"""
    killed = subprocess.run(
        [sys.executable, "-B", "-c", worker, str(path), str(committed)],
        capture_output=True,
        check=False,
        timeout=30,
        env=env,
    )
    assert killed.returncode == -signal.SIGKILL
    retained_body = b"kept second"
    if committed:
        (work / "f").write_bytes(b"unsampled newer work")
    else:
        assert b"SIGKILL at SQLite sync" in killed.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            RestoreRetentionReader.open(path, REPO)
    with (
        RestoreRetentionStore.open(path, REPO) as recovered,
        closing(plans.connect(path)) as db,
    ):
        before_retry = [(b"first",), (b"second",)] if committed else [(b"first",)]
        assert (
            db.execute("SELECT key FROM restore_retention ORDER BY key").fetchall()
            == before_retry
        )
        assert capture(recovered) == first
        second = capture(recovered, b"second", 1)
    assert first.working != second.working
    with RestoreRetentionReader.open(path, REPO) as reader:
        assert reader.retention_history(SPACE, KEY) == (first, second)
        for capture_key, body in (
            (b"first", b"kept first"),
            (b"second", retained_body),
        ):
            tree = reader.read_retained_state(
                SPACE, KEY, capture_key, RetainedRole.WORKING, max_file_bytes=100
            )
            assert tree[b"f",].data == body
    assert (work / "f").read_bytes() == (
        b"unsampled newer work" if committed else retained_body
    )
