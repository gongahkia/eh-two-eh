"""Qualify copy-out Prepared with independent bytes, native and SQL checks."""

import errno
import importlib
import os
import signal
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing

import pytest
import test_copy_out_stage_store as stages
import test_restore_plan_store as saves
from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.copy_out_prepared_store import CopyOutPreparedReader, CopyOutPreparedStore
from yeokcham.copy_out_stage_native import PrivateCopyOutStage
from yeokcham.copy_out_stage_store import CopyOutStageReader
from yeokcham.errors import ContentError
from yeokcham.object_files import StoreError

REPO, SPACE, KEY = stages.REPO, stages.SPACE, stages.KEY
probe = stages.probe


@pytest.fixture
def source(tmp_path):
    with stages.planned(tmp_path, store_type=CopyOutPreparedStore) as data:
        store, path, live, dest, target, recorded = data
        staged = stages.stage(store, recorded)
        yield store, path, live, dest, target, recorded, staged


def prepare(store, recorded, key=KEY):
    return store.prepare_copy_out(SPACE, key=key, plan=recorded.identity)


def identities(root):
    return {
        os.fsencode(path.relative_to(root)): (info.st_dev, info.st_ino, info.st_mode)
        for path in (root, *root.rglob("*"))
        for info in (path.lstat(),)
    }


def check_native(path, expected, descriptor):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        report = subprocess.run(
            [descriptor, str(fd)],
            pass_fds=(fd,),
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        mount, major, minor, kind, inode, handle = report.stdout.split()
        assert int(inode) == os.fstat(fd).st_ino
        assert (
            int(mount).to_bytes(8, "big"),
            int(major),
            int(minor),
            int(kind),
            bytes.fromhex(handle),
        ) == (
            expected.mount,
            expected.major,
            expected.minor,
            expected.kind,
            expected.handle,
        )
    finally:
        os.close(fd)


def sql_receipt(db, staged):
    assert db.execute(
        "SELECT plan,operation,token,evidence FROM copy_out_prepared"
    ).fetchall() == [
        (
            staged.recorded.identity.raw,
            staged.claim.operation.raw,
            staged.claim.token.raw,
            staged.evidence,
        )
    ]
    assert db.execute(
        "SELECT operation,plan,space,key,root FROM copy_out_prepared_pin"
    ).fetchall() == [
        (
            staged.claim.operation.raw,
            staged.recorded.identity.raw,
            SPACE.raw,
            KEY,
            staged.recorded.plan.target_state.raw,
        )
    ]
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


@pytest.mark.parametrize("kind", ("rich", "empty"))
def test_prepared_binds_exact_stage_request_and_roots_without_publication(
    tmp_path, kind, probe
):
    with stages.planned(tmp_path, kind, store_type=CopyOutPreparedStore) as data:
        store, path, live, dest, target, recorded = data
        staged = stages.stage(store, recorded)
        candidate = stages.path_for(path, staged.claim.token)
        before = identities(candidate)
        state = store.workspace(SPACE)
        with CopyOutPreparedReader.open(path, REPO) as reader:
            history = reader.history(SPACE)
            assert reader.inspect_copy_out_prepared(SPACE, KEY) is None
        prepared = prepare(store, recorded)
        assert prepared.staged == staged
        assert identities(candidate) == before
        assert stages.inventory(candidate) == stages.inventory(target)
        assert stages.locator(candidate).read_bytes() == staged.claim.encode()
        for member, key in (
            (candidate.parent.parent, staged.binding.staging),
            (candidate.parent, staged.binding.parent),
            (candidate, staged.binding.root),
            (stages.locator(candidate).parent, staged.binding.metadata),
            (stages.locator(candidate), staged.binding.marker),
        ):
            check_native(member, key, probe[2])
        assert not dest.exists() and list(dest.parent.iterdir()) == []
        assert (live / "f").read_bytes() == b"later live work"
        assert store.workspace(SPACE) == state
        with CopyOutPreparedReader.open(path, REPO) as reader:
            assert reader.inspect_copy_out_prepared(SPACE, KEY) == prepared
            assert reader.inspect_copy_out_prepared(SPACE, b"absent") is None
            assert reader.inspect_copy_out_stage(SPACE, KEY) == staged
            assert reader.inspect_copy_out_plan(SPACE, KEY) == recorded
            assert reader.history(SPACE) == history
            retained = reader.read_snapshot(recorded.plan.target)
            assert bool(retained) == (kind != "empty")
        with closing(saves.connect(path)) as db:
            sql_receipt(db, staged)
            assert (
                db.execute("SELECT operation FROM restore_active_owner").fetchall()
                == []
            )
            assert db.execute("SELECT root FROM copy_out_plan_pin").fetchall() == [
                (recorded.plan.target_state.raw,)
            ]


def test_requires_original_key_exact_plan_and_an_existing_seal(tmp_path):
    with stages.planned(tmp_path, store_type=CopyOutPreparedStore) as data:
        store, path, _, dest, _, recorded = data
        with pytest.raises(ContentError, match="original key"):
            prepare(store, recorded, b"wrong")
        with pytest.raises(StoreError, match="RequestMismatch"):
            store.prepare_copy_out(SPACE, key=KEY, plan=CopyOutPlanId(b"x" * 32))
        with pytest.raises(TypeError, match="exact CopyOutPlanId"):
            store.prepare_copy_out(SPACE, key=KEY, plan=recorded.identity.raw)
        with pytest.raises(ContentError, match="needs a sealed stage"):
            prepare(store, recorded)
        assert not dest.exists() and not (path / "staging").exists()
        staged = stages.stage(store, recorded)
        assert prepare(store, recorded).staged == staged


@pytest.mark.parametrize(
    "change", ("empty", "file", "link", "parent", "symlink-parent")
)
def test_occupied_or_rebound_destination_refuses_and_preserves_the_seal(source, change):
    store, path, _, dest, _, recorded, staged = source
    candidate = stages.path_for(path, staged.claim.token)
    before, native = stages.inventory(candidate), identities(candidate)
    moved = dest.parent.with_name("relocated")
    if change == "empty":
        dest.mkdir()
    elif change == "file":
        dest.write_bytes(b"unrelated destination")
    elif change == "link":
        dest.symlink_to("missing")
    else:
        dest.parent.rename(moved)
        if change == "parent":
            dest.parent.mkdir()
        else:
            dest.parent.symlink_to(moved, target_is_directory=True)
    occupant = dest.lstat() if change in ("empty", "file", "link") else None
    with pytest.raises(StoreError, match="DestinationExists|RecoveryRequired"):
        prepare(store, recorded)
    assert stages.inventory(candidate) == before and identities(candidate) == native
    assert stages.locator(candidate).read_bytes() == staged.claim.encode()
    if occupant is not None:
        assert dest.lstat() == occupant
    if change == "file":
        assert dest.read_bytes() == b"unrelated destination"
    with CopyOutPreparedReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_prepared(SPACE, KEY) is None
        assert reader.inspect_copy_out_stage(SPACE, KEY) == staged


@pytest.mark.parametrize(
    "change",
    (
        "bytes",
        "member-inode",
        "root-inode",
        "marker-bytes",
        "marker-inode",
        "marker-mode",
        "locator-child",
        "stage-parent",
        "git",
    ),
)
def test_stage_or_locator_drift_refuses_without_rebuilding_or_cleanup(source, change):
    store, path, _, dest, _, recorded, staged = source
    candidate = stages.path_for(path, staged.claim.token)
    marker = stages.locator(candidate)
    held = path.parent / "held"
    if change == "bytes":
        member = candidate / "f"
        stamp = member.stat()
        member.write_bytes(b"fake bytes")
        os.utime(member, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    elif change == "marker-bytes":
        marker.chmod(0o600)
        marker.write_bytes(
            bytes([marker.read_bytes()[0] ^ 1]) + marker.read_bytes()[1:]
        )
        marker.chmod(0o400)
    elif change in ("member-inode", "marker-inode"):
        member = candidate / "f" if change == "member-inode" else marker
        member.rename(held)
        member.write_bytes(held.read_bytes())
        member.chmod(stat.S_IMODE(held.stat().st_mode))
    elif change == "root-inode":
        candidate.rename(held)
        candidate.mkdir(mode=0o700)
        for member in held.iterdir():
            member.rename(candidate / member.name)
    elif change == "marker-mode":
        marker.chmod(0o600)
    elif change == "locator-child":
        (marker.parent / "foreign").write_bytes(b"preserve me")
    elif change == "stage-parent":
        candidate.parent.rename(held)
        candidate.parent.mkdir(mode=0o700)
        (held / candidate.name).rename(candidate)
    else:
        (candidate / ".git").write_bytes(b"foreign entry")
    changed, native = stages.inventory(candidate), identities(candidate)
    marker_bytes = marker.read_bytes()
    with pytest.raises((ContentError, StoreError)):
        prepare(store, recorded)
    assert stages.inventory(candidate) == changed and identities(candidate) == native
    assert marker.read_bytes() == marker_bytes and not dest.exists()
    with closing(saves.connect(path)) as db:
        assert db.execute("SELECT plan FROM copy_out_prepared").fetchall() == []
        assert db.execute("SELECT token FROM copy_out_stage_attempt").fetchall() == [
            (staged.claim.token.raw,)
        ]
        assert db.execute("SELECT evidence FROM copy_out_staged").fetchall() == [
            (staged.evidence,)
        ]


@pytest.mark.parametrize("change", ("occupied", "rebound", "bytes"))
def test_rechecks_after_sync_and_preserves_stage_on_failed_verification(source, change):
    store, path, _, dest, _, recorded, staged = source
    candidate = stages.path_for(path, staged.claim.token)
    inode = candidate.stat().st_ino

    def change_after_sync(event):
        if event != "copy-out-stage-synced":
            return
        if change == "occupied":
            dest.mkdir()
        elif change == "rebound":
            dest.parent.rename(dest.parent.with_name("moved"))
            dest.parent.mkdir()
        else:
            (candidate / "f").write_bytes(b"later private edit")

    store._metadata.fault = change_after_sync
    with pytest.raises((StoreError, ContentError)):
        prepare(store, recorded)
    store._metadata.fault = None
    assert stages.locator(candidate).read_bytes() == staged.claim.encode()
    assert candidate.stat().st_ino == inode
    with CopyOutPreparedReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_prepared(SPACE, KEY) is None
        assert reader.inspect_copy_out_stage(SPACE, KEY) == staged


@pytest.mark.parametrize("member", ("locator", "file"))
@pytest.mark.parametrize("failure", (errno.EIO, errno.ENOSPC))
def test_native_sync_error_preserves_stage_and_refuses_prepared(
    source, monkeypatch, member, failure
):
    store, path, _, dest, target, recorded, staged = source
    candidate = stages.path_for(path, staged.claim.token)
    native = identities(candidate)
    blocked = stages.locator(candidate) if member == "locator" else candidate / "f"
    fsync = os.fsync

    def fail_sync(fd):
        if os.readlink(f"/proc/self/fd/{fd}") == str(blocked):
            raise OSError(failure, "copy-out Prepared sync failure")
        fsync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail_sync)
        with pytest.raises(StoreError) as refused:
            prepare(store, recorded)
        assert refused.value.code == "RecoveryRequired"
        assert refused.value.__cause__.errno == failure
    with CopyOutPreparedReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_prepared(SPACE, KEY) is None
    assert identities(candidate) == native and not dest.exists()
    assert stages.inventory(candidate) == stages.inventory(target)
    assert prepare(store, recorded).staged == staged


def test_missing_pinned_content_refuses_even_with_an_intact_stage(source):
    store, path, _, dest, _, recorded, staged = source
    snapshot = path / "objects" / recorded.plan.target_state.hex()
    held = snapshot.with_name("held-object")
    snapshot.rename(held)
    with pytest.raises(ContentError):
        prepare(store, recorded)
    assert not dest.exists()
    held.rename(snapshot)
    assert prepare(store, recorded).staged == staged


def test_preparation_keeps_the_exact_save_after_source_continuation_and_relocation(
    source,
):
    store, path, live, dest, target, recorded, staged = source
    later = saves.save(store, b"independent continuation", b"before Prepared")
    os.mkfifo(live / "unobserved source")
    live.rename(live.with_name("relocated source"))
    current = store.workspace(SPACE)
    assert prepare(store, recorded).staged == staged
    assert store.workspace(SPACE) == current and current.cursor == later.capture
    assert stages.inventory(
        stages.path_for(path, staged.claim.token)
    ) == stages.inventory(target)
    assert not dest.exists()


def test_historical_replay_survives_later_work_without_resampling_stage_or_destination(
    source, monkeypatch
):
    store, path, live, dest, _, recorded, staged = source
    prepared = prepare(store, recorded)
    later = saves.save(store, b"later independent Save", b"after Prepared")
    live.rename(live.with_name("relocated source"))
    candidate = stages.path_for(path, staged.claim.token)
    candidate.rename(candidate.with_name("retained private stage"))
    dest.mkdir()
    (dest / "foreign").write_bytes(b"later output")

    def no_verification(*args, **kwargs):
        pytest.fail("historical Prepared replay resampled the private stage")

    monkeypatch.setattr(PrivateCopyOutStage, "verify", no_verification)
    with CopyOutPreparedStore.open(path, REPO) as reopened:
        assert prepare(reopened, recorded) == prepared
    with CopyOutPreparedReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_prepared(SPACE, KEY) == prepared
        assert reader.history(SPACE)[-1].identity == later.capture
    assert (dest / "foreign").read_bytes() == b"later output"
    with pytest.raises(StoreError, match="RequestMismatch"):
        store.prepare_copy_out(SPACE, key=KEY, plan=CopyOutPlanId(b"x" * 32))


_WORKER = """
import os
import signal
import sqlite3
import sys
from pathlib import Path
from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.copy_out_prepared_store import CopyOutPreparedStore
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.object_files import StoreError

path = Path(sys.argv[1])
mode = os.environ.get('YEOKCHAM_QUALIFY_SQL_FAULT')
with CopyOutPreparedStore.open(path, RepositoryId(b'r' * 32), timeout=5) as store:
    def stop(event):
        if event == sys.argv[3]:
            os.kill(os.getpid(), signal.SIGKILL)
        if event == 'copy-out-prepared-before-commit' and sys.argv[3] == 'journal-sync':
            os.environ['M1B1_FAULT_FILE'] = str(path / 'metadata.sqlite3-journal')
            os.environ['M1B1_FAULT_MODE'] = 'kill-sync'
        if event == 'copy-out-prepared-before-commit' and mode is not None:
            suffix = '' if mode == 'full-write' else '-journal'
            os.environ['M1B1_FAULT_FILE'] = str(path / ('metadata.sqlite3' + suffix))
            os.environ['M1B1_FAULT_MODE'] = mode
    store._metadata.fault = stop
    try:
        receipt = store.prepare_copy_out(WorkspaceId(b'w' * 16), key=b'original copy-out',
                                         plan=CopyOutPlanId.from_hex(sys.argv[2]))
    except StoreError as error:
        if mode is None:
            raise
        assert error.code == 'UncertainCommit', error
        expected = sqlite3.SQLITE_FULL if mode == 'full-write' else sqlite3.SQLITE_IOERR
        assert error.__cause__.sqlite_errorcode & 255 == expected
        sys.exit(74)
    print(receipt.staged.claim.operation.hex(), receipt.staged.claim.token.hex())
"""


@pytest.mark.parametrize(
    "cut",
    (
        "copy-out-stage-synced",
        "copy-out-prepared-before-commit",
        "journal-sync",
        "copy-out-prepared-committed",
    ),
)
def test_process_death_and_concurrent_original_key_retries(
    source, tmp_path, probe, cut
):
    store, path, live, dest, target, recorded, staged = source
    candidate = stages.path_for(path, staged.claim.token)
    native = identities(candidate)
    state = store.workspace(SPACE)
    command = [sys.executable, "-B", "-c", _WORKER, str(path), recorded.identity.hex()]
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "prepared-fault.so"
        importlib.import_module("persistent_attachment_boundaries").compile_faults(shim)
        env["LD_PRELOAD"] = str(shim)
    killed = subprocess.run(
        [*command, cut], capture_output=True, timeout=30, check=False, env=env
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr
    if cut == "journal-sync":
        assert b"SIGKILL at SQLite sync" in killed.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            CopyOutPreparedReader.open(path, REPO)
    with CopyOutPreparedStore.open(path, REPO), closing(saves.connect(path)) as db:
        assert db.execute("SELECT plan FROM copy_out_prepared").fetchall() == (
            [(recorded.identity.raw,)] if cut == "copy-out-prepared-committed" else []
        )
    assert identities(candidate) == native
    assert stages.inventory(candidate) == stages.inventory(target)
    assert stages.locator(candidate).read_bytes() == staged.claim.encode()
    assert not dest.exists() and (live / "f").read_bytes() == b"later live work"
    with (
        subprocess.Popen(
            [*command, "none"], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as first,
        subprocess.Popen(
            [*command, "none"], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as second,
    ):
        outputs = [child.communicate(timeout=20) for child in (first, second)]
        assert first.returncode == second.returncode == 0, outputs
    result = prepare(store, recorded)
    assert result.staged == staged and store.workspace(SPACE) == state
    expected = f"{staged.claim.operation.hex()} {staged.claim.token.hex()}"
    assert all(out.decode().strip() == expected for out, _ in outputs)
    assert identities(candidate) == native and not dest.exists()
    with closing(saves.connect(path)) as db:
        sql_receipt(db, staged)
        assert db.execute("SELECT token FROM copy_out_stage_attempt").fetchall() == [
            (staged.claim.token.raw,)
        ]


@pytest.mark.parametrize("mode", ("ioerr-sync", "full-write"))
def test_sqlite_flush_or_capacity_error_retains_the_preceding_authority(
    source, tmp_path, probe, mode
):
    store, path, _, dest, target, recorded, staged = source
    candidate = stages.path_for(path, staged.claim.token)
    native = identities(candidate)
    with closing(saves.connect(path)) as db:
        before = list(db.iterdump())
    shim = tmp_path / "sql-fault.so"
    importlib.import_module("persistent_attachment_boundaries").compile_faults(shim)
    failed = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            _WORKER,
            str(path),
            recorded.identity.hex(),
            "none",
        ],
        capture_output=True,
        timeout=30,
        check=False,
        env={**os.environ, "LD_PRELOAD": str(shim), "YEOKCHAM_QUALIFY_SQL_FAULT": mode},
    )
    assert failed.returncode == 74, failed.stderr
    with CopyOutPreparedStore.open(path, REPO), closing(saves.connect(path)) as db:
        assert list(db.iterdump()) == before
    assert identities(candidate) == native and not dest.exists()
    assert stages.inventory(candidate) == stages.inventory(target)
    assert prepare(store, recorded).staged == staged
    with closing(saves.connect(path)) as db:
        sql_receipt(db, staged)


def test_sql_enforces_exact_sealed_scope_and_immutable_receipt(source):
    store, path, _, dest, _, recorded, staged = source
    other = store.plan_copy_out(
        recorded.plan.target,
        target_state=recorded.plan.target_state,
        destination=dest.with_name("other"),
        key=b"other copy-out",
    )
    other_stage = stages.stage(store, other, key=b"other copy-out")
    with pytest.raises(StoreError, match="InvalidStore"):
        CopyOutStageReader.open(path, REPO)
    with closing(saves.connect(path)) as db:
        correct = (
            recorded.identity.raw,
            staged.claim.operation.raw,
            staged.claim.token.raw,
            staged.evidence,
        )
        for index in range(4):
            wrong = list(correct)
            wrong[index] = b"x" * len(wrong[index])
            with pytest.raises(
                sqlite3.IntegrityError, match="exact sealed copy-out attempt"
            ):
                db.execute("INSERT INTO copy_out_prepared VALUES(?,?,?,?)", wrong)
        for operation, token in (
            (other_stage.claim.operation.raw, staged.claim.token.raw),
            (staged.claim.operation.raw, other_stage.claim.token.raw),
            (other_stage.claim.operation.raw, other_stage.claim.token.raw),
        ):
            with pytest.raises(
                sqlite3.IntegrityError, match="exact sealed copy-out attempt"
            ):
                db.execute(
                    "INSERT INTO copy_out_prepared VALUES(?,?,?,?)",
                    (recorded.identity.raw, operation, token, staged.evidence),
                )
        assert db.execute("SELECT plan FROM copy_out_prepared").fetchall() == []
    prepare(store, recorded)
    with closing(saves.connect(path)) as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable copy-out Prepared"):
            db.execute("UPDATE copy_out_prepared SET evidence=?", (b"x" * 32,))
        with pytest.raises(sqlite3.IntegrityError, match="retained copy-out Prepared"):
            db.execute("DELETE FROM copy_out_prepared")
        sql_receipt(db, staged)
