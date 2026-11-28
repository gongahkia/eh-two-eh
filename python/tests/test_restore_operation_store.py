import errno
import importlib
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
import test_restore_plan_store as plan_fixtures
from yeokcham.attachment_control import (
    AttachmentClaimId,
    AttachmentSealId,
    AttachmentToken,
)
from yeokcham.attachment_writer import AttachmentReceipt
from yeokcham.errors import Code, ContentError
from yeokcham.object_files import StoreError
from yeokcham.restore_operation_progress import (
    OperationAction,
    OperationPhase,
    PauseReason,
)
from yeokcham.restore_operation_store import (
    RestoreOperationReader,
    RestoreOperationStore,
)
from yeokcham.restore_plan_store import RestorePlanReader, RestorePlanStore

REPO, SPACE = plan_fixtures.REPO, plan_fixtures.SPACE
probe = plan_fixtures.probe
KEY = b"original restore key"


@pytest.fixture
def tracked(tmp_path):
    path, work, stage = (tmp_path / part for part in ("store", "work", "staging"))
    work.mkdir(mode=0o700)
    stage.mkdir(mode=0o700)
    with RestoreOperationStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        attachment = store.attach(
            SPACE,
            parent=work,
            staging=stage,
            leaf=b"report",
            key=b"attach",
            token=AttachmentToken(os.urandom(16)),
        )
        target = plan_fixtures.save(store, b"earlier report", b"first")
        plan_fixtures.save(store, b"current report", b"second")
        plan = store.record_plan(
            expected=store.workspace(SPACE),
            attachment=attachment,
            target=target.capture,
            target_state=target.snapshot,
            key=KEY,
        )
        yield store, path, work / "report", plan


def test_tracks_pause_retry_and_historical_replay_without_worktree_mutation(tracked):
    store, path, work, plan = tracked
    working = work / "unsaved"
    working.write_bytes(b"keep original working bytes")
    before = store.workspace(SPACE)
    with RestoreOperationReader.open(path, REPO) as reader:
        assert reader.inspect_operation(SPACE, KEY) is None
    with pytest.raises(StoreError, match="InvalidStore"):
        RestorePlanReader.open(path, REPO)
    with pytest.raises(StoreError, match="InvalidStore"):
        RestorePlanStore.open(path, REPO)
    start = store.start_operation(SPACE, key=KEY)
    assert start.plan == plan
    assert start.progress.projection() == (0, "start", "pending-preparation", None)
    pause = store.pause_operation(SPACE, key=KEY, expected_serial=0)
    assert pause.identity == start.identity
    assert pause.progress.reason is PauseReason.REQUESTED
    with pytest.raises(StoreError, match="Stale"):
        store.retry_operation(SPACE, key=KEY, expected_serial=0)
    assert store.pause_operation(SPACE, key=KEY, expected_serial=0) == pause
    with RestoreOperationReader.open(path, REPO) as reader:
        assert reader.inspect_recovery(SPACE, KEY).blocker is None
        assert reader.inspect_operation(SPACE, KEY) == pause
    retry = store.retry_operation(SPACE, key=KEY, expected_serial=1)
    assert retry.progress.projection() == (2, "retry", "pending-preparation", None)
    assert retry.identity == start.identity
    assert store.start_operation(SPACE, key=KEY) == start
    assert store.pause_operation(SPACE, key=KEY, expected_serial=0) == pause
    assert store.retry_operation(SPACE, key=KEY, expected_serial=1) == retry
    assert store.workspace(SPACE) == before
    assert working.read_bytes() == b"keep original working bytes"
    with RestoreOperationReader.open(path, REPO) as reader:
        assert reader.inspect_operation(SPACE, KEY) == retry
        assert reader.operation_history(SPACE, KEY, after=0, limit=1) == (
            pause.progress,
        )
        assert reader.operation_history(SPACE, KEY) == (
            start.progress,
            pause.progress,
            retry.progress,
        )


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("location", PauseReason.ATTACHMENT_UNAVAILABLE),
        ("save", PauseReason.SPACE_CHANGED),
        ("missing", PauseReason.STATE_UNAVAILABLE),
        ("corrupt", PauseReason.STATE_INVALID),
    ],
)
def test_recovery_checks_revalidate_and_keep_blocked_work_paused(
    tracked, change, reason
):
    store, path, work, plan = tracked
    start = store.start_operation(SPACE, key=KEY)
    if change == "location":
        before, after = work, work.with_name("moved")
        before.rename(after)
    elif change == "save":
        plan_fixtures.save(store, b"later work", b"third")
    else:
        before = path / "objects" / plan.intent.target_state.hex()
        after = path.parent / "target-original"
        before.rename(after)
        if change == "corrupt":
            before.write_bytes(b"not the target State")
    with RestoreOperationReader.open(path, REPO) as reader:
        assert reader.inspect_recovery(SPACE, KEY).blocker is reason
        assert reader.inspect_operation(SPACE, KEY) == start
    blocked = store.retry_operation(SPACE, key=KEY, expected_serial=0)
    assert blocked.identity == start.identity
    assert blocked.progress.action is OperationAction.RETRY
    assert blocked.progress.phase is OperationPhase.PAUSED
    assert blocked.progress.reason is reason
    if change in {"location", "missing"}:
        after.rename(before)
        # Retrying the old attempt returns its historical result even after recovery.
        assert store.retry_operation(SPACE, key=KEY, expected_serial=0) == blocked
        retry = store.retry_operation(SPACE, key=KEY, expected_serial=1)
        assert retry.progress.projection() == (2, "retry", "pending-preparation", None)
    elif change == "corrupt":
        assert before.read_bytes() == b"not the target State"
    else:
        assert store.workspace(SPACE).version > plan.intent.version


def test_sql_keeps_original_owner_and_progress_append_only(tracked):
    store, path, _, plan = tracked
    start = store.start_operation(SPACE, key=KEY)
    with pytest.raises(ContentError) as missing:
        store.start_operation(SPACE, key=b"another key")
    assert missing.value.code is Code.UNAVAILABLE
    plan_fixtures.save(store, b"new baseline", b"new save")
    untracked = store.record_plan(
        expected=store.workspace(SPACE),
        key=b"another key",
        attachment=AttachmentReceipt(
            AttachmentClaimId(plan.intent.attachment_claim),
            AttachmentSealId(plan.intent.attachment_seal),
        ),
        target=plan.intent.target,
        target_state=plan.intent.target_state,
    )
    with closing(plan_fixtures.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        for sql, parameters in (
            ("UPDATE restore_operation SET id=zeroblob(16)", ()),
            ("DELETE FROM restore_operation", ()),
            ("DELETE FROM restore_plan_intent", ()),
            ("UPDATE restore_operation_event SET serial=9", ()),
            ("DELETE FROM restore_operation_event", ()),
            (
                "INSERT OR REPLACE INTO restore_operation_event SELECT * FROM restore_operation_event",
                (),
            ),
            (
                "INSERT INTO restore_operation VALUES(?,?,0)",
                (bytes(16), plan.identity.raw),
            ),
            (
                "INSERT INTO restore_operation VALUES(?,?,0)",
                (bytes(16), untracked.identity.raw),
            ),
            (
                "INSERT INTO restore_operation_event VALUES(?,2,'retry','pending-preparation',NULL)",
                (start.identity.raw,),
            ),
            (
                "INSERT INTO restore_operation_event VALUES(?,1,'retry','applying',NULL)",
                (start.identity.raw,),
            ),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql, parameters)
        assert db.execute("SELECT intent FROM restore_operation").fetchall() == [
            (plan.identity.raw,)
        ]
        assert db.execute("SELECT serial FROM restore_operation_event").fetchall() == [
            (0,)
        ]


@pytest.mark.parametrize(
    "failure",
    [
        OSError(errno.EIO, "fixture read fault"),
        StoreError("StorageIO", "fixture read fault"),
    ],
)
def test_unverified_state_pauses_and_retries_after_read_recovers(
    tracked, monkeypatch, failure
):
    store, path, _, _ = tracked
    store.start_operation(SPACE, key=KEY)

    def unavailable(_fd, **_bounds):
        raise failure

    with monkeypatch.context() as patch:
        patch.setattr(store._metadata._files, "_read_frame", unavailable)
        paused = store.retry_operation(SPACE, key=KEY, expected_serial=0)
    assert paused.progress.reason is PauseReason.STATE_UNVERIFIED
    with RestoreOperationReader.open(path, REPO) as reader:
        check = reader.inspect_recovery(SPACE, KEY)
        assert check.operation == paused and check.blocker is None
    retry = store.retry_operation(SPACE, key=KEY, expected_serial=1)
    assert retry.progress.phase is OperationPhase.PENDING_PREPARATION


def _command(path, mode):
    worker = """
import os,sys
from pathlib import Path
from yeokcham.identities import RepositoryId,WorkspaceId
from yeokcham.restore_operation_store import RestoreOperationStore
with RestoreOperationStore.open(Path(sys.argv[1]),RepositoryId(b'r'*32),timeout=5) as store:
    result=store.retry_operation(WorkspaceId(b'w'*16),key=b'original restore key',expected_serial=1)
    if sys.argv[2]=='lose':
        os._exit(73)
    print(result.identity.hex(),result.progress.serial)
"""
    return [sys.executable, "-B", "-c", worker, str(path), mode]


def test_retry_survives_rollback_lost_response_and_concurrent_callers(
    tracked, tmp_path, probe
):
    store, path, _, _ = tracked
    store.start_operation(SPACE, key=KEY)
    pause = store.pause_operation(SPACE, key=KEY, expected_serial=0)
    fault = tmp_path / "commit.so"
    importlib.import_module("persistent_attachment_boundaries").compile_faults(fault)
    killed = subprocess.run(
        _command(path, "normal"),
        capture_output=True,
        check=False,
        timeout=30,
        env={
            **os.environ,
            "LD_PRELOAD": str(fault),
            "M1B1_FAULT_FILE": str(path / "metadata.sqlite3-journal"),
            "M1B1_FAULT_MODE": "kill-sync",
        },
    )
    assert (
        killed.returncode == -signal.SIGKILL
        and b"SIGKILL at SQLite sync" in killed.stderr
    )
    with pytest.raises(StoreError, match="RecoveryRequired"):
        RestoreOperationReader.open(path, REPO)
    with (
        RestoreOperationStore.open(path, REPO),
        closing(plan_fixtures.connect(path)) as db,
    ):
        assert db.execute(
            "SELECT max(serial) FROM restore_operation_event"
        ).fetchone() == (1,)
    lost = subprocess.run(
        _command(path, "lose"), capture_output=True, check=False, timeout=30
    )
    assert lost.returncode == 73 and not lost.stdout, lost.stderr
    command = _command(path, "normal")
    with (
        subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as first,
        subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as second,
    ):
        for child in (first, second):
            stdout, stderr = child.communicate(timeout=20)
            assert child.returncode == 0, stderr
            assert stdout.decode().split() == [pause.identity.hex(), "2"]
    with RestoreOperationReader.open(path, REPO) as reader:
        assert tuple(
            event.serial for event in reader.operation_history(SPACE, KEY)
        ) == (0, 1, 2)
