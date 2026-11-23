"""Qualify copy-out Materialized against independent native, byte and SQL facts."""

import errno
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager

import pytest
import test_copy_out_applying_store as applying
import test_copy_out_prepared_store as prepared
import test_copy_out_stage_store as stages
import test_restore_plan_store as saves
from yeokcham import _observation_linux as linux
from yeokcham.copy_out_applying_store import CopyOutApplyingReader
from yeokcham.copy_out_materialized_store import (
    CopyOutMaterializedReader,
    CopyOutMaterializedStore,
    MaterializedCopyOut,
    PausedCopyOutMaterialization,
)
from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.copy_out_publish_native import CopyOutPublisher
from yeokcham.copy_out_stage_native import PrivateCopyOutStage
from yeokcham.errors import ContentError
from yeokcham.object_files import StoreError

REPO, SPACE, KEY = stages.REPO, stages.SPACE, stages.KEY
probe = stages.probe


@contextmanager
def published(root, kind="small", *, store_type=CopyOutMaterializedStore):
    with stages.planned(root, kind, store_type=store_type) as data:
        store, path, live, dest, target, recorded = data
        staged = stages.stage(store, recorded)
        prepared.prepare(store, recorded)
        applying.begin(store, recorded)
        receipt = applying.publish(store, recorded)
        yield store, path, live, dest, target, recorded, staged, receipt


@pytest.fixture
def source(tmp_path):
    with published(tmp_path) as data:
        yield data


def materialize(store, recorded, key=KEY):
    return store.materialize_copy_out(SPACE, key=key, plan=recorded.identity)


def sql_state(path):
    result = applying.sql_state(path)
    with closing(saves.connect(path)) as db:
        for table in ("copy_out_materialized", "copy_out_materialization_pause"):
            result[table] = db.execute(f"SELECT * FROM {table}").fetchall()
    return result


def no_installation(monkeypatch):
    def refuse(*args, **kwargs):
        pytest.fail("Materialized attempted to install or rebuild files")

    monkeypatch.setattr(CopyOutPublisher, "publish", refuse)
    monkeypatch.setattr(PrivateCopyOutStage, "build", refuse)
    monkeypatch.setattr(linux._LIBC, "renameat2", refuse)


def assert_retained(path, staged):
    applying.assert_pins(path, staged)
    with closing(saves.connect(path)) as db:
        assert db.execute("SELECT token FROM copy_out_stage_attempt").fetchall() == [
            (staged.claim.token.raw,)
        ]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


@pytest.mark.parametrize("kind", ("rich", "empty"))
def test_materialized_reverifies_exact_installed_state_locator_and_parent(
    tmp_path, probe, monkeypatch, kind
):
    with published(tmp_path, kind) as data:
        store, path, live, dest, target, recorded, staged, receipt = data
        no_installation(monkeypatch)
        native = prepared.identities(dest)
        before = sql_state(path)
        current = store.workspace(SPACE)
        with CopyOutMaterializedReader.open(path, REPO) as reader:
            assert reader.inspect_copy_out_materialized(SPACE, KEY) is None
        result = materialize(store, recorded)
        assert isinstance(result, MaterializedCopyOut)
        assert (
            result.published == receipt and result.state == recorded.plan.target_state
        )
        assert prepared.identities(dest) == native
        assert stages.inventory(dest) == stages.inventory(target)
        assert stages.locator(dest).read_bytes() == staged.claim.encode()
        assert not stages.path_for(path, staged.claim.token).exists()
        assert store.workspace(SPACE) == current
        assert (live / "f").read_bytes() == b"later live work"
        for member, key in (
            (dest.parent, recorded.plan.parent.keys[-1]),
            (dest, staged.binding.root),
            (stages.locator(dest).parent, staged.binding.metadata),
            (stages.locator(dest), staged.binding.marker),
        ):
            prepared.check_native(member, key, probe[2])
        after = sql_state(path)
        for table in before.keys() - {"copy_out_materialized"}:
            assert after[table] == before[table]
        assert after["copy_out_materialized"] == [
            (
                recorded.identity.raw,
                receipt.evidence,
                recorded.plan.target_state.raw,
                result.evidence,
            )
        ]
        with CopyOutMaterializedReader.open(path, REPO) as reader:
            assert reader.inspect_copy_out_materialized(SPACE, KEY) == result
            assert reader.verify_copy_out_materialized(SPACE, KEY) == result
            assert reader.inspect_copy_out_materialized(SPACE, b"missing") is None
            assert reader.inspect_copy_out_publication(SPACE, KEY) == receipt
            retained = reader.read_snapshot(recorded.plan.target)
            assert bool(retained) is (kind != "empty")
        with closing(saves.connect(path)) as db:
            assert db.execute(
                "SELECT operation,plan,space,key,root FROM copy_out_materialized_pin"
            ).fetchall() == [
                (
                    staged.claim.operation.raw,
                    recorded.identity.raw,
                    SPACE.raw,
                    KEY,
                    result.state.raw,
                )
            ]
        assert_retained(path, staged)


def test_requires_exact_original_request_and_recorded_publication(
    tmp_path, monkeypatch
):
    with stages.planned(tmp_path, store_type=CopyOutMaterializedStore) as data:
        store, path, _, dest, _, recorded = data
        staged = stages.stage(store, recorded)
        prepared.prepare(store, recorded)
        applying.begin(store, recorded)
        no_installation(monkeypatch)
        with pytest.raises(ContentError, match="acknowledged copy-out publication"):
            materialize(store, recorded)
        with pytest.raises(ContentError, match="original key"):
            materialize(store, recorded, b"wrong")
        with pytest.raises(StoreError, match="RequestMismatch"):
            store.materialize_copy_out(SPACE, key=KEY, plan=CopyOutPlanId(b"x" * 32))
        with pytest.raises(TypeError, match="exact CopyOutPlanId"):
            store.materialize_copy_out(SPACE, key=KEY, plan=recorded.identity.raw)
        assert stages.path_for(path, staged.claim.token).exists() and not dest.exists()
        assert sql_state(path)["copy_out_materialized"] == []
        assert sql_state(path)["copy_out_materialization_pause"] == []


def test_publication_pause_cannot_be_materialized(tmp_path):
    with stages.planned(tmp_path, store_type=CopyOutMaterializedStore) as data:
        store, path, _, dest, _, recorded = data
        stages.stage(store, recorded)
        prepared.prepare(store, recorded)
        applying.begin(store, recorded)
        dest.mkdir()
        with pytest.raises(StoreError, match="DestinationExists"):
            applying.publish(store, recorded)
        with pytest.raises(StoreError, match="publication is paused"):
            materialize(store, recorded)
        assert sql_state(path)["copy_out_materialized"] == []
        assert sql_state(path)["copy_out_materialization_pause"] == []


@pytest.mark.parametrize(
    "change",
    (
        "bytes",
        "member-mode",
        "link",
        "extra",
        "marker-inode",
        "marker-mode",
        "locator-child",
        "root",
        "parent",
        "symlink-parent",
        "missing",
        "stage-slot",
    ),
)
def test_publication_receipt_does_not_admit_drift_at_materialized(
    source, monkeypatch, change
):
    store, path, _, dest, _, recorded, staged, receipt = source
    held = path.parent / "held"
    if change == "bytes":
        member = dest / "f"
        stamp = member.stat()
        member.write_bytes(b"fake bytes")
        os.utime(member, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    elif change == "member-mode":
        (dest / "f").chmod(0o700)
    elif change == "link":
        (dest / "f").rename(held)
        (dest / "f").symlink_to(held)
    elif change == "extra":
        (dest / "later work").write_bytes(b"preserve external bytes")
    elif change == "marker-inode":
        marker = stages.locator(dest)
        marker.rename(held)
        marker.write_bytes(held.read_bytes())
        marker.chmod(0o400)
    elif change == "marker-mode":
        stages.locator(dest).chmod(0o600)
    elif change == "locator-child":
        (stages.locator(dest).parent / "foreign").write_bytes(
            b"preserve metadata child"
        )
    elif change == "root":
        dest.rename(held)
        shutil.copytree(held, dest, symlinks=True)
    elif change in ("parent", "symlink-parent"):
        dest.parent.rename(held)
        if change == "parent":
            dest.parent.mkdir()
            dest.mkdir()
            (dest / "foreign").write_bytes(b"preserve replacement")
        else:
            dest.parent.symlink_to(held, target_is_directory=True)
    elif change == "missing":
        dest.rename(held)
    else:
        candidate = stages.path_for(path, staged.claim.token)
        candidate.mkdir()
        (candidate / "foreign").write_bytes(b"preserve reappeared slot")
    roots = [
        root
        for root in (dest, held, stages.path_for(path, staged.claim.token))
        if root.is_dir() and not root.is_symlink()
    ]
    contents = [stages.inventory(root) for root in roots]
    native = [prepared.identities(root) for root in roots]
    assert applying.publish(store, recorded) == receipt
    no_installation(monkeypatch)
    with pytest.raises(StoreError, match="RecoveryRequired"):
        materialize(store, recorded)
    assert [stages.inventory(root) for root in roots] == contents
    assert [prepared.identities(root) for root in roots] == native
    facts = sql_state(path)
    assert facts["copy_out_materialized"] == []
    assert facts["copy_out_materialization_pause"] == [
        (recorded.identity.raw, receipt.evidence)
    ]
    with CopyOutMaterializedReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_materialized(
            SPACE, KEY
        ) == PausedCopyOutMaterialization(receipt)
        assert reader.inspect_copy_out_publication(SPACE, KEY) == receipt
    with pytest.raises(StoreError, match="explicit Recovery"):
        materialize(store, recorded)
    assert_retained(path, staged)


def test_source_continuation_and_historical_replay_preserve_later_output_work(
    source, monkeypatch
):
    store, path, live, dest, _, recorded, _, _ = source
    later = saves.save(store, b"later source Save", b"source continuation")
    moved_source = live.with_name("source elsewhere")
    live.rename(moved_source)
    os.mkfifo(moved_source / "unobserved source")
    result = materialize(store, recorded)
    current = store.workspace(SPACE)
    assert current.cursor == later.capture
    held = dest.with_name("retained export")
    dest.rename(held)
    dest.mkdir()
    (dest / "foreign").write_bytes(b"later external output")
    before = sql_state(path)

    def no_verify(*args, **kwargs):
        pytest.fail("historical Materialized replay reverified the filesystem")

    with monkeypatch.context() as patch:
        patch.setattr(CopyOutPublisher, "verify_installed", no_verify)
        with CopyOutMaterializedStore.open(path, REPO) as reopened:
            assert materialize(reopened, recorded) == result
        with CopyOutMaterializedReader.open(path, REPO) as reader:
            assert reader.inspect_copy_out_materialized(SPACE, KEY) == result
    with CopyOutMaterializedReader.open(path, REPO) as reader:
        with pytest.raises(StoreError, match="RecoveryRequired"):
            reader.verify_copy_out_materialized(SPACE, KEY)
        assert reader.inspect_copy_out_materialized(SPACE, KEY) == result
    assert (dest / "foreign").read_bytes() == b"later external output"
    assert held.is_dir() and store.workspace(SPACE) == current
    assert sql_state(path) == before


def test_benign_mtime_change_is_reverified_as_the_exact_state(source):
    store, path, _, dest, _, recorded, staged, receipt = source
    member = dest / "f"
    stamp = member.stat()
    os.utime(member, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000_000))
    result = materialize(store, recorded)
    assert result.evidence != receipt.evidence
    assert result.state == recorded.plan.target_state
    with CopyOutMaterializedReader.open(path, REPO) as reader:
        os.utime(member, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 2_000_000_000))
        assert reader.verify_copy_out_materialized(SPACE, KEY) == result
    assert_retained(path, staged)


def test_missing_pinned_state_refuses_without_reconstructing_the_installed_tree(source):
    store, path, _, dest, target, recorded, staged, receipt = source
    member = path / "objects" / recorded.plan.target_state.hex()
    held = path.parent / "retained State object"
    member.rename(held)
    native = prepared.identities(dest)
    with pytest.raises(StoreError, match="RecoveryRequired"):
        materialize(store, recorded)
    assert prepared.identities(dest) == native
    assert stages.inventory(dest) == stages.inventory(target)
    held.rename(member)
    with pytest.raises(StoreError, match="explicit Recovery"):
        materialize(store, recorded)
    assert sql_state(path)["copy_out_materialization_pause"] == [
        (recorded.identity.raw, receipt.evidence)
    ]
    assert_retained(path, staged)


_WORKER = """
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
from yeokcham import _observation_linux as linux
from yeokcham.copy_out_materialized_store import CopyOutMaterializedStore
from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.copy_out_publish_native import CopyOutPublisher
from yeokcham.copy_out_stage_native import PrivateCopyOutStage
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.object_files import StoreError

path = Path(sys.argv[1])
cut = sys.argv[3]
mode = os.environ.get('YC_SQL_FAULT')
def no_installation(*args, **kwargs):
    raise AssertionError('Materialized attempted installation or rebuilding')
linux._LIBC.renameat2 = no_installation
CopyOutPublisher.publish = no_installation
PrivateCopyOutStage.build = no_installation
with CopyOutMaterializedStore.open(path, RepositoryId(b'r' * 32), timeout=5) as store:
    def stop(event):
        if event != cut:
            return
        if mode is None:
            os.kill(os.getpid(), signal.SIGKILL)
        else:
            suffix = '' if mode == 'full-write' else '-journal'
            os.environ['M1B1_FAULT_FILE'] = str(path / ('metadata.sqlite3' + suffix))
            os.environ['M1B1_FAULT_MODE'] = mode
    store._metadata.fault = stop
    try:
        result = store.materialize_copy_out(WorkspaceId(b'w' * 16), key=b'original copy-out',
                                           plan=CopyOutPlanId.from_hex(sys.argv[2]))
    except StoreError as error:
        if mode not in ('ioerr-sync','full-write'):
            raise
        assert error.code == 'UncertainCommit', error
        expected = sqlite3.SQLITE_FULL if mode == 'full-write' else sqlite3.SQLITE_IOERR
        assert error.__cause__.sqlite_errorcode & 255 == expected
        sys.exit(74)
    print(json.dumps([result.state.hex(), result.evidence.hex()]), flush=True)
"""


def command(path, recorded, cut="none"):
    return [
        sys.executable,
        "-B",
        "-c",
        _WORKER,
        str(path),
        recorded.identity.hex(),
        cut,
    ]


_CUTS = (
    ("copy-out-installed-stage-parent-synced", None, False),
    ("copy-out-installed-destination-parent-synced", None, False),
    ("copy-out-stage-synced", None, False),
    ("copy-out-installed-verified", None, False),
    ("copy-out-materialized-before-commit", None, False),
    ("copy-out-materialized-before-commit", "kill-sync", False),
    ("copy-out-materialized-committed", None, True),
)


@pytest.mark.parametrize("cut,mode,committed", _CUTS)
def test_process_death_and_concurrent_retries_never_reinstall(
    source, tmp_path, probe, cut, mode, committed
):
    store, path, live, dest, target, recorded, staged, receipt = source
    before = sql_state(path)
    native = prepared.identities(dest)
    child = subprocess.run(
        command(path, recorded, cut),
        capture_output=True,
        check=False,
        timeout=30,
        env=applying.fault_environment(tmp_path, probe, mode) if mode else None,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    if mode:
        assert b"SIGKILL at SQLite sync" in child.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            CopyOutMaterializedReader.open(path, REPO)
    with CopyOutMaterializedStore.open(path, REPO):
        recovered = sql_state(path)
    assert bool(recovered["copy_out_materialized"]) is committed
    for table in before.keys() - {"copy_out_materialized"}:
        assert recovered[table] == before[table]
    assert prepared.identities(dest) == native
    assert stages.inventory(dest) == stages.inventory(target)
    assert stages.locator(dest).read_bytes() == staged.claim.encode()
    assert (live / "f").read_bytes() == b"later live work"
    assert not stages.path_for(path, staged.claim.token).exists()
    retry = command(path, recorded)
    with (
        subprocess.Popen(
            retry, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as first,
        subprocess.Popen(
            retry, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as second,
    ):
        outputs = [process.communicate(timeout=30) for process in (first, second)]
        assert first.returncode == second.returncode == 0, outputs
    result = materialize(store, recorded)
    expected = [result.state.hex(), result.evidence.hex()]
    assert all(json.loads(out) == expected for out, _ in outputs)
    assert sql_state(path)["copy_out_materialized"] == [
        (recorded.identity.raw, receipt.evidence, result.state.raw, result.evidence)
    ]
    assert prepared.identities(dest) == native
    assert_retained(path, staged)


@pytest.mark.parametrize(
    "transaction", ("copy-out-materialized", "copy-out-materialization-pause")
)
@pytest.mark.parametrize("mode", ("ioerr-sync", "full-write"))
def test_sqlite_commit_failure_preserves_the_previous_authority(
    source, tmp_path, probe, transaction, mode
):
    store, path, _, dest, _, recorded, staged, _ = source
    pause = transaction.endswith("-pause")
    if pause:
        (dest / "f").write_bytes(b"later output bytes")
    native = prepared.identities(dest)
    content = stages.inventory(dest)
    before = sql_state(path)
    child = subprocess.run(
        command(path, recorded, transaction + "-before-commit"),
        capture_output=True,
        check=False,
        timeout=30,
        env=applying.fault_environment(tmp_path, probe, mode),
    )
    assert child.returncode == 74, child.stderr
    with CopyOutMaterializedStore.open(path, REPO):
        assert sql_state(path) == before
    assert prepared.identities(dest) == native and stages.inventory(dest) == content
    if pause:
        with pytest.raises(StoreError, match="RecoveryRequired"):
            materialize(store, recorded)
        assert len(sql_state(path)["copy_out_materialization_pause"]) == 1
    else:
        materialize(store, recorded)
        assert len(sql_state(path)["copy_out_materialized"]) == 1
    assert_retained(path, staged)


@pytest.mark.parametrize(
    "cut,mode,committed",
    (
        ("copy-out-materialization-pause-before-commit", None, False),
        ("copy-out-materialization-pause-before-commit", "kill-sync", False),
        ("copy-out-materialization-pause-committed", None, True),
    ),
)
def test_pause_commit_interruption_preserves_later_output_bytes(
    source, tmp_path, probe, cut, mode, committed
):
    store, path, _, dest, _, recorded, staged, receipt = source
    (dest / "f").write_bytes(b"preserve later bytes")
    native = prepared.identities(dest)
    child = subprocess.run(
        command(path, recorded, cut),
        capture_output=True,
        check=False,
        timeout=30,
        env=applying.fault_environment(tmp_path, probe, mode) if mode else None,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    if mode:
        assert b"SIGKILL at SQLite sync" in child.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            CopyOutMaterializedReader.open(path, REPO)
    with CopyOutMaterializedStore.open(path, REPO):
        assert bool(sql_state(path)["copy_out_materialization_pause"]) is committed
    with pytest.raises(StoreError, match="RecoveryRequired"):
        materialize(store, recorded)
    assert sql_state(path)["copy_out_materialization_pause"] == [
        (recorded.identity.raw, receipt.evidence)
    ]
    assert sql_state(path)["copy_out_materialized"] == []
    assert prepared.identities(dest) == native
    assert (dest / "f").read_bytes() == b"preserve later bytes"
    assert_retained(path, staged)


@pytest.mark.parametrize(
    "member", ("stage-parent", "destination-parent", "locator", "file")
)
@pytest.mark.parametrize("failure", (errno.EIO, errno.ENOSPC))
def test_native_sync_failure_retains_installed_files_and_records_a_pause(
    source, monkeypatch, member, failure
):
    store, path, _, dest, target, recorded, staged, receipt = source
    candidate = stages.path_for(path, staged.claim.token)
    native = prepared.identities(dest)
    blocked = {
        "stage-parent": candidate.parent,
        "destination-parent": dest.parent,
        "locator": stages.locator(dest),
        "file": dest / "f",
    }[member]
    fsync = os.fsync

    def fail_sync(fd):
        if os.readlink(f"/proc/self/fd/{fd}") == str(blocked):
            raise OSError(failure, "injected Materialized sync failure")
        fsync(fd)

    with monkeypatch.context() as patch:
        no_installation(patch)
        patch.setattr(os, "fsync", fail_sync)
        with pytest.raises(StoreError, match="RecoveryRequired"):
            materialize(store, recorded)
    assert prepared.identities(dest) == native
    assert stages.inventory(dest) == stages.inventory(target)
    assert sql_state(path)["copy_out_materialized"] == []
    assert sql_state(path)["copy_out_materialization_pause"] == [
        (recorded.identity.raw, receipt.evidence)
    ]
    with pytest.raises(StoreError, match="explicit Recovery"):
        materialize(store, recorded)
    assert_retained(path, staged)


@pytest.mark.parametrize("change", ("bytes", "locator", "parent", "git"))
def test_rechecks_after_sync_refuse_drift_and_relocated_parents(source, change):
    store, path, _, dest, _, recorded, staged, receipt = source
    held = path.parent / "held"

    def change_after_sync(event):
        if event != "copy-out-stage-synced":
            return
        if change == "bytes":
            (dest / "f").write_bytes(b"later output work")
        elif change == "locator":
            marker = stages.locator(dest)
            marker.rename(held)
            marker.write_bytes(held.read_bytes())
            marker.chmod(0o400)
        elif change == "parent":
            dest.parent.rename(held)
            dest.parent.mkdir()
            dest.mkdir()
            (dest / "foreign").write_bytes(b"keep replacement")
        else:
            (dest / ".git").write_bytes(b"keep unexpected entry")

    store._metadata.fault = change_after_sync
    with pytest.raises(StoreError, match="RecoveryRequired"):
        materialize(store, recorded)
    store._metadata.fault = None
    if change == "bytes":
        assert (dest / "f").read_bytes() == b"later output work"
    elif change == "locator":
        assert (
            held.read_bytes()
            == stages.locator(dest).read_bytes()
            == staged.claim.encode()
        )
    elif change == "parent":
        assert (held / dest.name / "f").read_bytes() == b"Save bytes"
        assert (dest / "foreign").read_bytes() == b"keep replacement"
    else:
        assert (dest / ".git").read_bytes() == b"keep unexpected entry"
    assert sql_state(path)["copy_out_materialized"] == []
    assert sql_state(path)["copy_out_materialization_pause"] == [
        (recorded.identity.raw, receipt.evidence)
    ]
    assert_retained(path, staged)


def test_sql_requires_exact_publication_state_and_exclusive_materialized_outcome(
    source,
):
    store, path, _, dest, _, recorded, staged, receipt = source
    with pytest.raises(StoreError, match="InvalidStore"):
        CopyOutApplyingReader.open(path, REPO)
    correct = (
        recorded.identity.raw,
        receipt.evidence,
        recorded.plan.target_state.raw,
        b"e" * 32,
    )
    with closing(saves.connect(path)) as db:
        for index in range(3):
            wrong = list(correct)
            wrong[index] = b"x" * 32
            with pytest.raises(
                sqlite3.IntegrityError,
                match="exact publication, State and unpaused owner",
            ):
                db.execute("INSERT INTO copy_out_materialized VALUES(?,?,?,?)", wrong)
        with pytest.raises(sqlite3.IntegrityError, match="exact pending publication"):
            db.execute(
                "INSERT INTO copy_out_materialization_pause VALUES(?,?)",
                (recorded.identity.raw, b"x" * 32),
            )
    result = materialize(store, recorded)
    other_key = b"other copy-out"
    other = store.plan_copy_out(
        recorded.plan.target,
        target_state=recorded.plan.target_state,
        destination=dest.with_name("other"),
        key=other_key,
    )
    stages.stage(store, other, key=other_key)
    prepared.prepare(store, other, key=other_key)
    applying.begin(store, other, key=other_key)
    other_receipt = applying.publish(store, other, key=other_key)
    with (
        closing(saves.connect(path)) as db,
        pytest.raises(
            sqlite3.IntegrityError, match="exact publication, State and unpaused owner"
        ),
    ):
        db.execute(
            "INSERT INTO copy_out_materialized VALUES(?,?,?,?)",
            (
                other.identity.raw,
                receipt.evidence,
                other.plan.target_state.raw,
                result.evidence,
            ),
        )
    (dest.with_name("other") / "later").write_bytes(b"keep later output")
    with pytest.raises(StoreError, match="RecoveryRequired"):
        materialize(store, other, key=other_key)
    with closing(saves.connect(path)) as db:
        for table in ("copy_out_materialized", "copy_out_materialization_pause"):
            with pytest.raises(
                sqlite3.IntegrityError, match="immutable copy-out Materialized"
            ):
                db.execute(f"UPDATE {table} SET plan=plan")
            with pytest.raises(
                sqlite3.IntegrityError, match="retained copy-out Materialized"
            ):
                db.execute(f"DELETE FROM {table}")
        with pytest.raises(sqlite3.IntegrityError, match="exact pending publication"):
            db.execute(
                "INSERT INTO copy_out_materialization_pause VALUES(?,?)",
                (recorded.identity.raw, receipt.evidence),
            )
        with pytest.raises(sqlite3.IntegrityError, match="unpaused owner"):
            db.execute(
                "INSERT INTO copy_out_materialized VALUES(?,?,?,?)",
                (
                    other.identity.raw,
                    other_receipt.evidence,
                    other.plan.target_state.raw,
                    b"e" * 32,
                ),
            )
        assert db.execute("SELECT root FROM copy_out_materialized_pin").fetchall() == [
            (staged.recorded.plan.target_state.raw,)
        ]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


_ATTACH_OTHER = """
from pathlib import Path
import sys
from yeokcham.attachment_control import AttachmentToken
from yeokcham.copy_out_materialized_store import CopyOutMaterializedStore
from yeokcham.identities import RepositoryId, WorkspaceId
with CopyOutMaterializedStore.open(Path(sys.argv[1]), RepositoryId(b'r' * 32), timeout=5) as store:
    space = WorkspaceId(b'z' * 16)
    store.register_workspace(space)
    store.attach(space, parent=Path(sys.argv[2]), staging=Path(sys.argv[3]), leaf=b'work',
                 key=b'other attachment', token=AttachmentToken(b'z' * 16))
"""


@pytest.mark.parametrize("when", ("before-verification", "after-verification"))
def test_recorded_attachment_scope_is_rechecked_before_materialized_commit(
    source, when
):
    store, path, _, dest, target, recorded, staged, receipt = source
    other = path.parent / "other Space"
    other.mkdir(mode=0o700)
    current = store.workspace(SPACE)
    native = prepared.identities(dest)

    def change_scope():
        child = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                _ATTACH_OTHER,
                str(path),
                str(other),
                str(dest.parent),
            ],
            capture_output=True,
            check=False,
            timeout=30,
        )
        assert child.returncode == 0, child.stderr

    if when == "before-verification":
        change_scope()
    else:

        def event(name):
            if name == "copy-out-installed-verified":
                change_scope()

        store._metadata.fault = event
    with pytest.raises(StoreError, match="RecoveryRequired"):
        materialize(store, recorded)
    store._metadata.fault = None
    assert (other / "work" / ".yeokcham-v2" / "attachment.cbor").is_file()
    assert stages.inventory(dest) == stages.inventory(target)
    assert prepared.identities(dest) == native
    assert store.workspace(SPACE) == current
    assert sql_state(path)["copy_out_materialized"] == []
    assert sql_state(path)["copy_out_materialization_pause"] == [
        (recorded.identity.raw, receipt.evidence)
    ]
    assert_retained(path, staged)
