"""Qualify Applying and exclusive copy-out publication with external oracles."""

import ctypes
import errno
import importlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import ExitStack, closing

import pytest
import test_copy_out_prepared_store as prepared
import test_copy_out_stage_store as stages
import test_restore_plan_store as saves
from yeokcham import _observation_linux as linux
from yeokcham.copy_out_applying_store import (
    CopyOutApplyingReader,
    CopyOutApplyingStore,
    PausedCopyOut,
)
from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.copy_out_prepared_store import CopyOutPreparedReader
from yeokcham.copy_out_publish_native import CopyOutPublisher
from yeokcham.copy_out_stage_native import PrivateCopyOutStage
from yeokcham.errors import ContentError
from yeokcham.identities import RepositoryId
from yeokcham.object_files import StoreError

REPO, SPACE, KEY = stages.REPO, stages.SPACE, stages.KEY
probe = stages.probe


@pytest.fixture
def source(tmp_path):
    with stages.planned(tmp_path, store_type=CopyOutApplyingStore) as data:
        store, path, live, dest, target, recorded = data
        staged = stages.stage(store, recorded)
        ready = prepared.prepare(store, recorded)
        assert ready.staged == staged
        yield store, path, live, dest, target, recorded, staged


def begin(store, recorded, key=KEY):
    return store.begin_copy_out(SPACE, key=key, plan=recorded.identity)


def publish(store, recorded, key=KEY):
    return store.publish_copy_out(SPACE, key=key, plan=recorded.identity)


def sql_state(path):
    with closing(saves.connect(path)) as db:
        return {
            table: db.execute(f"SELECT * FROM {table}").fetchall()
            for table in (
                "space",
                "save",
                "copy_out_stage_request",
                "copy_out_stage_attempt",
                "copy_out_staged",
                "copy_out_prepared",
                "copy_out_applying",
                "copy_out_published",
                "copy_out_publication_pause",
            )
        }


def assert_pins(path, staged):
    with closing(saves.connect(path)) as db:
        prepared.sql_receipt(db, staged)
        assert db.execute(
            "SELECT operation,plan,space,key,root FROM copy_out_applying_pin"
        ).fetchall() == [
            (
                staged.claim.operation.raw,
                staged.recorded.identity.raw,
                SPACE.raw,
                staged.recorded.key,
                staged.recorded.plan.target_state.raw,
            )
        ]


@pytest.mark.parametrize("kind", ("rich", "empty"))
def test_authorizes_before_moving_and_publishes_the_complete_tree(
    tmp_path, kind, probe
):
    with stages.planned(tmp_path, kind, store_type=CopyOutApplyingStore) as data:
        store, path, live, dest, target, recorded = data
        staged = stages.stage(store, recorded)
        ready = prepared.prepare(store, recorded)
        candidate = stages.path_for(path, staged.claim.token)
        native = prepared.identities(candidate)
        state = store.workspace(SPACE)
        original = sql_state(path)
        with pytest.raises(ContentError, match="durable Applying"):
            publish(store, recorded)
        applying = begin(store, recorded)
        assert applying.prepared == ready
        assert candidate.exists() and not dest.exists()
        assert prepared.identities(candidate) == native
        with CopyOutApplyingReader.open(path, REPO) as reader:
            assert reader.inspect_copy_out_applying(SPACE, KEY) == applying
            assert reader.inspect_copy_out_publication(SPACE, KEY) is None
        receipt = publish(store, recorded)
        assert receipt.applying == applying
        assert not candidate.exists()
        assert stages.inventory(dest) == stages.inventory(target)
        assert prepared.identities(dest) == native
        assert stages.locator(dest).read_bytes() == staged.claim.encode()
        for member, key in (
            (dest, staged.binding.root),
            (stages.locator(dest).parent, staged.binding.metadata),
            (stages.locator(dest), staged.binding.marker),
        ):
            prepared.check_native(member, key, probe[2])
        assert (live / "f").read_bytes() == b"later live work"
        assert store.workspace(SPACE) == state
        final = sql_state(path)
        for table in original.keys() - {"copy_out_applying", "copy_out_published"}:
            assert final[table] == original[table]
        assert final["copy_out_applying"] == [
            (
                recorded.identity.raw,
                staged.claim.operation.raw,
                staged.claim.token.raw,
                staged.evidence,
            )
        ]
        assert final["copy_out_published"] == [
            (recorded.identity.raw, receipt.evidence)
        ]
        assert_pins(path, staged)
        with CopyOutApplyingReader.open(path, REPO) as reader:
            assert reader.inspect_copy_out_publication(SPACE, KEY) == receipt
            assert reader.inspect_copy_out_applying(SPACE, b"missing") is None


def test_exact_original_key_and_prepared_are_required(tmp_path):
    with stages.planned(tmp_path, store_type=CopyOutApplyingStore) as data:
        store, path, _, dest, _, recorded = data
        stages.stage(store, recorded)
        with pytest.raises(ContentError, match="Prepared"):
            begin(store, recorded)
        prepared.prepare(store, recorded)
        for method in (store.begin_copy_out, store.publish_copy_out):
            with pytest.raises(ContentError, match="original key"):
                method(SPACE, key=b"wrong", plan=recorded.identity)
            with pytest.raises(StoreError, match="RequestMismatch"):
                method(SPACE, key=KEY, plan=CopyOutPlanId(b"x" * 32))
            with pytest.raises(TypeError, match="exact CopyOutPlanId"):
                method(SPACE, key=KEY, plan=recorded.identity.raw)
        assert not dest.exists() and sql_state(path)["copy_out_applying"] == []


@pytest.mark.parametrize("change", ("occupied", "parent", "bytes", "locator"))
def test_applying_requalifies_prepared_and_preserves_it_on_refusal(source, change):
    store, path, _, dest, _, recorded, staged = source
    candidate = stages.path_for(path, staged.claim.token)
    if change == "occupied":
        dest.mkdir()
    elif change == "parent":
        dest.parent.rename(dest.parent.with_name("moved"))
        dest.parent.mkdir()
    elif change == "bytes":
        (candidate / "f").write_bytes(b"changed private bytes")
    else:
        (stages.locator(candidate).parent / "foreign").write_bytes(b"retain")
    native = prepared.identities(candidate)
    with pytest.raises((StoreError, ContentError)):
        begin(store, recorded)
    assert prepared.identities(candidate) == native
    assert sql_state(path)["copy_out_applying"] == []
    assert sql_state(path)["copy_out_publication_pause"] == []


@pytest.mark.parametrize(
    "change", ("empty", "file", "link", "bytes", "locator", "parent", "missing")
)
def test_publication_refuses_drift_and_records_a_retained_pause(source, change):
    store, path, _, dest, _, recorded, staged = source
    applying = begin(store, recorded)
    candidate = stages.path_for(path, staged.claim.token)
    held = path.parent / "held"
    if change == "empty":
        dest.mkdir()
    elif change == "file":
        dest.write_bytes(b"foreign output")
    elif change == "link":
        dest.symlink_to("missing")
    elif change == "bytes":
        member = candidate / "f"
        stamp = member.stat()
        member.write_bytes(b"fake bytes")
        os.utime(member, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    elif change == "locator":
        marker = stages.locator(candidate)
        marker.rename(held)
        marker.write_bytes(held.read_bytes())
        marker.chmod(0o400)
    elif change == "parent":
        dest.parent.rename(held)
        dest.parent.mkdir()
    else:
        candidate.rename(held)
    code = (
        "DestinationExists"
        if change in ("empty", "file", "link")
        else "RecoveryRequired"
    )
    with pytest.raises(StoreError) as refused:
        publish(store, recorded)
    assert refused.value.code == code
    if change in ("bytes", "locator", "parent"):
        assert candidate.exists() and not dest.exists()
    if change == "file":
        assert dest.read_bytes() == b"foreign output"
    with CopyOutApplyingReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_publication(SPACE, KEY) == PausedCopyOut(
            applying, code
        )
    with pytest.raises(StoreError, match="explicit Recovery"):
        publish(store, recorded)
    assert begin(store, recorded) == applying
    assert_pins(path, staged)


def test_successful_receipts_replay_after_later_work_without_native_publication(
    source, monkeypatch
):
    store, path, live, dest, _, recorded, _ = source
    applying = begin(store, recorded)
    receipt = publish(store, recorded)
    later = saves.save(store, b"later independent Save", b"later Save after copy-out")
    (dest / "f").write_bytes(b"later output edit")
    live.rename(live.with_name("relocated source"))

    def no_publication(*args, **kwargs):
        pytest.fail("historical replay performed native copy-out work")

    monkeypatch.setattr(CopyOutPublisher, "publish", no_publication)
    monkeypatch.setattr(PrivateCopyOutStage, "verify", no_publication)
    with CopyOutApplyingStore.open(path, REPO) as reopened:
        assert begin(reopened, recorded) == applying
        assert publish(reopened, recorded) == receipt
        assert reopened.workspace(SPACE).cursor == later.capture
    assert (dest / "f").read_bytes() == b"later output edit"


_WORKER = """
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
import time
from yeokcham.copy_out_applying_store import CopyOutApplyingStore
from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.object_files import StoreError

path, plan, repo, key, method, cut = sys.argv[1:]
path = Path(path)
mode = os.environ.get('YC_SQL_FAULT')
with CopyOutApplyingStore.open(path, RepositoryId.from_hex(repo), timeout=5) as store:
    def stop(event):
        if event == 'copy-out-publication-renamed':
            with (path.parent / 'renames.log').open('ab') as log:
                log.write(b'renamed\\n')
                log.flush()
                os.fsync(log.fileno())
        if cut == 'race' and event == 'copy-out-publication-before-rename':
            barrier = Path(os.environ['YC_RACE_BARRIER'])
            (barrier / (repo + '.ready')).touch(exist_ok=False)
            deadline = time.monotonic() + 20
            while not (barrier / (repo + '.go')).exists():
                assert time.monotonic() < deadline, 'race barrier timeout'
                time.sleep(.01)
        if event != cut:
            return
        if mode is None:
            os.kill(os.getpid(), signal.SIGKILL)
        else:
            suffix = '' if mode == 'full-write' else '-journal'
            os.environ['M1B1_FAULT_FILE'] = str(path / ('metadata.sqlite3' + suffix))
            os.environ['M1B1_FAULT_MODE'] = mode
    store._metadata.fault = stop
    args = dict(key=bytes.fromhex(key), plan=CopyOutPlanId.from_hex(plan))
    try:
        if method in ('begin', 'finish'):
            store.begin_copy_out(WorkspaceId(b'w' * 16), **args)
        receipt = None if method == 'begin' else store.publish_copy_out(WorkspaceId(b'w' * 16), **args)
    except StoreError as error:
        if mode in ('ioerr-sync', 'full-write'):
            assert error.code == 'UncertainCommit', error
            expected = sqlite3.SQLITE_FULL if mode == 'full-write' else sqlite3.SQLITE_IOERR
            assert error.__cause__.sqlite_errorcode & 255 == expected
            sys.exit(74)
        if cut == 'race':
            assert error.code == 'DestinationExists', error
            print(json.dumps({'code': error.code}), flush=True)
            sys.exit(0)
        raise
    print(json.dumps({'code': 'Applying' if receipt is None else 'Published'}), flush=True)
"""


def command(path, recorded, method, cut="none"):
    return [
        sys.executable,
        "-B",
        "-c",
        _WORKER,
        str(path),
        recorded.identity.hex(),
        recorded.plan.repository.hex(),
        recorded.key.hex(),
        method,
        cut,
    ]


def fault_environment(tmp_path, probe, mode):
    shim = tmp_path / "copy-out-faults.so"
    importlib.import_module("persistent_attachment_boundaries").compile_faults(shim)
    return {**os.environ, "LD_PRELOAD": str(shim), "YC_SQL_FAULT": mode}


_CUTS = (
    ("begin", "copy-out-stage-synced", None, False, False, False),
    ("begin", "copy-out-applying-before-commit", None, False, False, False),
    ("begin", "copy-out-applying-before-commit", "kill-sync", False, False, False),
    ("begin", "copy-out-applying-committed", None, True, False, False),
    ("publish", "copy-out-publication-before-rename", None, True, False, False),
    ("publish", "copy-out-publication-renamed", None, True, False, True),
    ("publish", "copy-out-publication-stage-parent-synced", None, True, False, True),
    (
        "publish",
        "copy-out-publication-destination-parent-synced",
        None,
        True,
        False,
        True,
    ),
    ("publish", "copy-out-publication-verified", None, True, False, True),
    ("publish", "copy-out-publication-before-commit", None, True, False, True),
    ("publish", "copy-out-publication-before-commit", "kill-sync", True, False, True),
    ("publish", "copy-out-publication-committed", None, True, True, True),
)


@pytest.mark.parametrize("method,cut,mode,authorized,acknowledged,installed", _CUTS)
def test_process_death_classifies_exact_placement_and_concurrent_retries(
    source, tmp_path, probe, method, cut, mode, authorized, acknowledged, installed
):
    store, path, live, dest, target, recorded, staged = source
    candidate = stages.path_for(path, staged.claim.token)
    native = prepared.identities(candidate)
    before = sql_state(path)
    if method == "publish":
        begin(store, recorded)
    child = subprocess.run(
        command(path, recorded, method, cut),
        capture_output=True,
        timeout=30,
        check=False,
        env=fault_environment(tmp_path, probe, mode) if mode else None,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    if mode:
        assert b"SIGKILL at SQLite sync" in child.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            CopyOutApplyingReader.open(path, REPO)
    with CopyOutApplyingStore.open(path, REPO):
        state = sql_state(path)
    assert bool(state["copy_out_applying"]) is authorized
    assert bool(state["copy_out_published"]) is acknowledged
    assert state["copy_out_publication_pause"] == []
    actual = dest if installed else candidate
    assert actual.exists() and (
        not candidate.exists() if installed else not dest.exists()
    )
    assert prepared.identities(actual) == native
    assert stages.inventory(actual) == stages.inventory(target)
    assert stages.locator(actual).read_bytes() == staged.claim.encode()
    assert (live / "f").read_bytes() == b"later live work"
    retry = command(path, recorded, "finish")
    with (
        subprocess.Popen(
            retry, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as first,
        subprocess.Popen(
            retry, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as second,
    ):
        outputs = [worker.communicate(timeout=30) for worker in (first, second)]
        assert first.returncode == second.returncode == 0, outputs
    assert all(json.loads(out) == {"code": "Published"} for out, _ in outputs)
    assert (path.parent / "renames.log").read_bytes() == b"renamed\n"
    assert prepared.identities(dest) == native and not candidate.exists()
    final = sql_state(path)
    assert final["space"] == before["space"] and final["save"] == before["save"]
    assert len(final["copy_out_applying"]) == len(final["copy_out_published"]) == 1
    assert final["copy_out_stage_attempt"] == before["copy_out_stage_attempt"]
    assert_pins(path, staged)


@pytest.mark.parametrize(
    "change", ("bytes", "locator", "root", "parent", "missing", "both")
)
def test_interrupted_publication_never_adopts_a_changed_or_foreign_post_pair(
    source, change
):
    store, path, _, dest, target, recorded, staged = source
    begin(store, recorded)
    killed = subprocess.run(
        command(path, recorded, "publish", "copy-out-publication-renamed"),
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr
    candidate = stages.path_for(path, staged.claim.token)
    held = path.parent / "held"
    if change == "bytes":
        member = dest / "f"
        stamp = member.stat()
        member.write_bytes(b"fake bytes")
        os.utime(member, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    elif change == "locator":
        marker = stages.locator(dest)
        marker.rename(held)
        marker.write_bytes(held.read_bytes())
        marker.chmod(0o400)
    elif change == "root":
        dest.rename(held)
        shutil.copytree(held, dest, symlinks=True)
    elif change == "parent":
        dest.parent.rename(held)
        dest.parent.mkdir()
        dest.mkdir()
        (dest / "foreign").write_bytes(b"preserve external output")
    elif change == "missing":
        dest.rename(held)
    else:
        shutil.copytree(dest, candidate, symlinks=True)
    roots = [node for node in (dest, held, candidate) if node.is_dir()]
    inventories = [stages.inventory(node) for node in roots]
    native = [prepared.identities(node) for node in roots]
    with pytest.raises(StoreError):
        publish(store, recorded)
    assert [stages.inventory(node) for node in roots] == inventories
    assert [prepared.identities(node) for node in roots] == native
    assert (path.parent / "renames.log").read_bytes() == b"renamed\n"
    assert sql_state(path)["copy_out_published"] == []
    assert len(sql_state(path)["copy_out_publication_pause"]) == 1
    assert_pins(path, staged)
    if change == "root":
        assert stages.inventory(held) == stages.inventory(target)


def test_matching_installed_bytes_with_benign_mtime_change_can_be_acknowledged(source):
    store, path, _, dest, target, recorded, staged = source
    begin(store, recorded)
    killed = subprocess.run(
        command(path, recorded, "publish", "copy-out-publication-renamed"),
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr
    member = dest / "f"
    stamp = member.stat()
    os.utime(member, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000_000))
    receipt = publish(store, recorded)
    assert receipt.evidence != staged.evidence
    assert stages.inventory(dest) == stages.inventory(target)
    assert (path.parent / "renames.log").read_bytes() == b"renamed\n"
    assert_pins(path, staged)


@pytest.mark.parametrize("member", ("stage-parent", "destination-parent", "locator"))
@pytest.mark.parametrize("failure", (errno.EIO, errno.ENOSPC))
def test_sync_failure_after_rename_pauses_and_retains_the_whole_tree(
    source, monkeypatch, member, failure
):
    store, path, _, dest, target, recorded, staged = source
    begin(store, recorded)
    candidate = stages.path_for(path, staged.claim.token)
    native = prepared.identities(candidate)
    moved = False
    real_sync = os.fsync
    blocked = {
        "stage-parent": candidate.parent,
        "destination-parent": dest.parent,
        "locator": stages.locator(dest),
    }[member]

    def event(name):
        nonlocal moved
        if name == "copy-out-publication-renamed":
            moved = True

    def sync(fd):
        if moved and os.readlink(f"/proc/self/fd/{fd}") == str(blocked):
            raise OSError(failure, "injected copy-out parent/locator sync failure")
        real_sync(fd)

    store._metadata.fault = event
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", sync)
        with pytest.raises(StoreError, match="RecoveryRequired"):
            publish(store, recorded)
    store._metadata.fault = None
    assert moved and not candidate.exists()
    assert prepared.identities(dest) == native
    assert stages.inventory(dest) == stages.inventory(target)
    assert_pins(path, staged)
    with pytest.raises(StoreError, match="explicit Recovery"):
        publish(store, recorded)


@pytest.mark.parametrize(
    "method,transaction",
    (("begin", "copy-out-applying"), ("publish", "copy-out-publication")),
)
@pytest.mark.parametrize("mode", ("ioerr-sync", "full-write"))
def test_sqlite_failure_retains_authority_and_retries_the_native_pair(
    source, tmp_path, probe, method, transaction, mode
):
    store, path, _, dest, target, recorded, staged = source
    candidate = stages.path_for(path, staged.claim.token)
    if method == "publish":
        begin(store, recorded)
    before = sql_state(path)
    child = subprocess.run(
        command(path, recorded, method, transaction + "-before-commit"),
        capture_output=True,
        timeout=30,
        check=False,
        env=fault_environment(tmp_path, probe, mode),
    )
    assert child.returncode == 74, child.stderr
    with CopyOutApplyingStore.open(path, REPO):
        assert sql_state(path) == before
    if method == "publish":
        assert not candidate.exists() and stages.inventory(dest) == stages.inventory(
            target
        )
    else:
        assert candidate.exists() and not dest.exists()
    begin(store, recorded)
    receipt = publish(store, recorded)
    assert_pins(path, staged)
    assert sql_state(path)["copy_out_published"] == [
        (recorded.identity.raw, receipt.evidence)
    ]


@pytest.mark.parametrize(
    "cut,mode,paused",
    (
        ("copy-out-publication-pause-before-commit", None, False),
        ("copy-out-publication-pause-before-commit", "kill-sync", False),
        ("copy-out-publication-pause-committed", None, True),
    ),
)
def test_pause_commit_interruption_preserves_the_occupied_destination(
    source, tmp_path, probe, cut, mode, paused
):
    store, path, _, dest, _, recorded, staged = source
    begin(store, recorded)
    dest.mkdir()
    (dest / "foreign").write_bytes(b"retain foreign output")
    candidate = stages.path_for(path, staged.claim.token)
    native = prepared.identities(candidate)
    child = subprocess.run(
        command(path, recorded, "publish", cut),
        capture_output=True,
        timeout=30,
        check=False,
        env=fault_environment(tmp_path, probe, mode) if mode else None,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    if mode:
        assert b"SIGKILL at SQLite sync" in child.stderr
    with CopyOutApplyingStore.open(path, REPO):
        assert bool(sql_state(path)["copy_out_publication_pause"]) is paused
    with pytest.raises(StoreError, match="DestinationExists"):
        publish(store, recorded)
    assert prepared.identities(candidate) == native
    assert (dest / "foreign").read_bytes() == b"retain foreign output"
    assert_pins(path, staged)


@pytest.mark.parametrize(
    "change", ("parent-before", "parent-after", "root-before", "staging-parent-before")
)
def test_final_native_bindings_refuse_substitution_and_preserve_both_locations(
    source, change
):
    store, path, _, dest, target, recorded, staged = source
    begin(store, recorded)
    candidate = stages.path_for(path, staged.claim.token)
    held = path.parent / "held"
    renamed = False

    def change_binding(event):
        nonlocal renamed
        if event == "copy-out-publication-renamed":
            renamed = True
        if event == "copy-out-publication-before-rename":
            if change == "parent-before":
                dest.parent.rename(held)
                dest.parent.mkdir()
            elif change == "root-before":
                candidate.rename(held)
                shutil.copytree(held, candidate, symlinks=True)
            elif change == "staging-parent-before":
                candidate.parent.rename(held)
                candidate.parent.mkdir(mode=0o700)
                shutil.copytree(held / candidate.name, candidate, symlinks=True)
        if event == "copy-out-publication-renamed" and change == "parent-after":
            dest.parent.rename(held)
            dest.parent.mkdir()
            dest.mkdir()
            (dest / "foreign").write_bytes(b"preserve replacement")

    store._metadata.fault = change_binding
    with pytest.raises(StoreError, match="RecoveryRequired"):
        publish(store, recorded)
    store._metadata.fault = None
    assert renamed is (change == "parent-after")
    if change == "parent-after":
        assert not candidate.exists()
        assert stages.inventory(held / dest.name) == stages.inventory(target)
        assert (dest / "foreign").read_bytes() == b"preserve replacement"
    else:
        assert candidate.exists() and not dest.exists()
    assert sql_state(path)["copy_out_published"] == []
    assert_pins(path, staged)


@pytest.mark.parametrize(
    "failure",
    (errno.EINVAL, errno.ENOSYS, errno.EXDEV, errno.EACCES, errno.EIO, errno.ENOSPC),
)
def test_no_replace_errors_have_no_replacing_or_recursive_fallback(
    source, monkeypatch, failure
):
    store, path, _, dest, target, recorded, staged = source
    begin(store, recorded)
    candidate = stages.path_for(path, staged.claim.token)
    native = prepared.identities(candidate)
    calls = []

    def fail_rename(source_fd, source_name, destination_fd, destination_name, flags):
        assert flags == 1
        assert source_name == staged.claim.token.hex().encode()
        assert destination_name == recorded.plan.leaf
        assert os.fstat(source_fd).st_ino == candidate.parent.stat().st_ino
        assert os.fstat(destination_fd).st_ino == dest.parent.stat().st_ino
        calls.append(flags)
        ctypes.set_errno(failure)
        return -1

    def no_fallback(*args, **kwargs):
        pytest.fail("exclusive publication used a replacing fallback")

    monkeypatch.setattr(linux._LIBC, "renameat2", fail_rename)
    monkeypatch.setattr(os, "rename", no_fallback)
    monkeypatch.setattr(os, "replace", no_fallback)
    with pytest.raises(StoreError, match="RecoveryRequired"):
        publish(store, recorded)
    assert calls == [1] and not dest.exists()
    assert prepared.identities(candidate) == native
    assert stages.inventory(candidate) == stages.inventory(target)
    assert_pins(path, staged)


def test_source_continuation_and_relocation_do_not_change_the_selected_export(source):
    store, path, live, dest, target, recorded, staged = source
    later = saves.save(store, b"source continuation", b"continued source")
    moved = live.with_name("source elsewhere")
    live.rename(moved)
    os.mkfifo(moved / "unobserved source")
    current = store.workspace(SPACE)
    begin(store, recorded)
    publish(store, recorded)
    assert store.workspace(SPACE) == current and current.cursor == later.capture
    assert stages.inventory(dest) == stages.inventory(target)
    assert (moved / "f").read_bytes() == b"later live work"
    assert_pins(path, staged)


@pytest.mark.parametrize("order", ("first", "second", "simultaneous"))
def test_two_repositories_contend_for_one_absent_destination(tmp_path, probe, order):
    roots = [tmp_path / name for name in ("first", "second")]
    barrier, output = tmp_path / "barrier", tmp_path / "shared"
    for directory in (*roots, barrier, output):
        directory.mkdir(mode=0o700)
    repositories = [REPO, RepositoryId(b"s" * 32)]
    key = b"cross-store copy-out"
    destination = output / "export"
    with ExitStack() as stack:
        sources, recorded, staged, states = [], [], [], []
        for root, repository in zip(roots, repositories, strict=True):
            data = stack.enter_context(
                stages.planned(
                    root, store_type=CopyOutApplyingStore, repository=repository
                )
            )
            store, path, _, _, _, initial = data
            plan = store.plan_copy_out(
                initial.plan.target,
                target_state=initial.plan.target_state,
                destination=destination,
                key=key,
            )
            stage = stages.stage(store, plan, key=key)
            prepared.prepare(store, plan, key=key)
            begin(store, plan, key=key)
            sources.append(data)
            recorded.append(plan)
            staged.append(stage)
            states.append(store.workspace(SPACE))
        workers = [
            stack.enter_context(
                subprocess.Popen(
                    command(data[1], plan, "publish", "race"),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env={**os.environ, "YC_RACE_BARRIER": str(barrier)},
                )
            )
            for data, plan in zip(sources, recorded, strict=True)
        ]
        deadline = time.monotonic() + 15
        while not all(
            (barrier / (repository.hex() + ".ready")).exists()
            for repository in repositories
        ):
            assert time.monotonic() < deadline, [worker.poll() for worker in workers]
            time.sleep(0.01)
        if order == "simultaneous":
            for repository in repositories:
                (barrier / (repository.hex() + ".go")).touch()
            outputs = [worker.communicate(timeout=30) for worker in workers]
        else:
            first = 0 if order == "first" else 1
            (barrier / (repositories[first].hex() + ".go")).touch()
            first_output = workers[first].communicate(timeout=30)
            (barrier / (repositories[1 - first].hex() + ".go")).touch()
            second_output = workers[1 - first].communicate(timeout=30)
            outputs = [None, None]
            outputs[first], outputs[1 - first] = first_output, second_output
        assert all(worker.returncode == 0 for worker in workers), outputs
        codes = [json.loads(out[0])["code"] for out in outputs]
        assert sorted(codes) == ["DestinationExists", "Published"]
        winner = codes.index("Published")
        if order != "simultaneous":
            assert winner == (0 if order == "first" else 1)
        loser = 1 - winner
        prepared.check_native(destination, staged[winner].binding.root, probe[2])
        assert stages.locator(destination).read_bytes() == staged[winner].claim.encode()
        for index, (store, path, _, _, target, _) in enumerate(sources):
            candidate = stages.path_for(path, staged[index].claim.token)
            assert candidate.exists() is (index == loser)
            assert stages.inventory(
                destination if index == winner else candidate
            ) == stages.inventory(target)
            assert store.workspace(SPACE) == states[index]
            facts = sql_state(path)
            assert bool(facts["copy_out_published"]) is (index == winner)
            assert bool(facts["copy_out_publication_pause"]) is (index == loser)
            with closing(saves.connect(path)) as db:
                assert db.execute(
                    "SELECT root FROM copy_out_applying_pin"
                ).fetchall() == [(recorded[index].plan.target_state.raw,)]
                assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            with pytest.raises(StoreError, match="RecoveryRequired"):
                store.plan_copy_out(
                    recorded[index].plan.target,
                    target_state=recorded[index].plan.target_state,
                    destination=destination / "nested export",
                    key=b"nested while claimed",
                )


def test_sql_scopes_authority_and_retains_mutually_exclusive_outcomes(source):
    store, path, _, dest, _, recorded, staged = source
    with pytest.raises(StoreError, match="InvalidStore"):
        CopyOutPreparedReader.open(path, REPO)
    correct = (
        recorded.identity.raw,
        staged.claim.operation.raw,
        staged.claim.token.raw,
        staged.evidence,
    )
    with closing(saves.connect(path)) as db:
        for index in range(4):
            wrong = list(correct)
            wrong[index] = b"x" * len(wrong[index])
            with pytest.raises(sqlite3.IntegrityError, match="exact Prepared copy-out"):
                db.execute("INSERT INTO copy_out_applying VALUES(?,?,?,?)", wrong)
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute(
                "INSERT INTO copy_out_published VALUES(?,?)",
                (recorded.identity.raw, b"x" * 32),
            )
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute(
                "INSERT INTO copy_out_publication_pause VALUES(?,?)",
                (recorded.identity.raw, "RecoveryRequired"),
            )
    begin(store, recorded)
    receipt = publish(store, recorded)
    other_key = b"other export"
    other = store.plan_copy_out(
        recorded.plan.target,
        target_state=recorded.plan.target_state,
        destination=dest.with_name("other"),
        key=other_key,
    )
    stages.stage(store, other, key=other_key)
    prepared.prepare(store, other, key=other_key)
    begin(store, other, key=other_key)
    dest.with_name("other").mkdir()
    with pytest.raises(StoreError, match="DestinationExists"):
        publish(store, other, key=other_key)
    with closing(saves.connect(path)) as db:
        for table in (
            "copy_out_applying",
            "copy_out_published",
            "copy_out_publication_pause",
        ):
            with pytest.raises(
                sqlite3.IntegrityError, match="immutable copy-out Applying"
            ):
                db.execute(f"UPDATE {table} SET plan=plan")
            with pytest.raises(
                sqlite3.IntegrityError, match="retained copy-out Applying"
            ):
                db.execute(f"DELETE FROM {table}")
        with pytest.raises(
            sqlite3.IntegrityError, match="published copy-out receipt is historical"
        ):
            db.execute(
                "INSERT INTO copy_out_publication_pause VALUES(?,?)",
                (recorded.identity.raw, "RecoveryRequired"),
            )
        with pytest.raises(sqlite3.IntegrityError, match="explicit Recovery"):
            db.execute(
                "INSERT INTO copy_out_published VALUES(?,?)",
                (other.identity.raw, receipt.evidence),
            )
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


@pytest.mark.parametrize("mode", ("ioerr-sync", "full-write"))
def test_pause_sql_failure_reports_uncertainty_without_releasing_applying(
    source, tmp_path, probe, mode
):
    store, path, _, dest, _, recorded, staged = source
    begin(store, recorded)
    dest.mkdir()
    (dest / "foreign").write_bytes(b"retain foreign output")
    before = sql_state(path)
    child = subprocess.run(
        command(path, recorded, "publish", "copy-out-publication-pause-before-commit"),
        capture_output=True,
        timeout=30,
        check=False,
        env=fault_environment(tmp_path, probe, mode),
    )
    assert child.returncode == 74, child.stderr
    with CopyOutApplyingStore.open(path, REPO):
        assert sql_state(path) == before
    with pytest.raises(StoreError, match="DestinationExists"):
        publish(store, recorded)
    assert stages.path_for(path, staged.claim.token).exists()
    assert (dest / "foreign").read_bytes() == b"retain foreign output"
    assert_pins(path, staged)
