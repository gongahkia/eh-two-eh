"""Qualify managed capture through the real Space and native observation boundary."""

import errno
import os
import signal
import stat
import subprocess
import sys
from contextlib import contextmanager

import pytest
import test_restore_executor_qualification as executor
import test_restore_symlink_qualification as symlinks
from yeokcham import content, managed_capture
from yeokcham.errors import Code, ContentError
from yeokcham.identities import WorkspaceId
from yeokcham.managed_capture import ManagedCaptureReader, ManagedCaptureStore
from yeokcham.object_files import StoreError

REPO, SPACE = executor.REPO, executor.SPACE


@pytest.fixture
def space(tmp_path):
    with executor.attached(tmp_path, store_type=ManagedCaptureStore) as data:
        yield data


def test_automatic_observation_reuses_ordinary_history_and_preserves_pause(space):
    store, path, work, _ = space
    with pytest.raises(ContentError, match="not registered"):
        store.reconcile_managed(SPACE)
    registered = store.register_managed(SPACE)
    assert registered.checked_ns is None and registered.last_capture is None

    (work / "f").write_bytes(b"first edit")
    first = store.reconcile_managed(SPACE)
    assert first.checked_ns is not None and first.failure is None and first.last_capture
    rows = executor.rows(path, "SELECT * FROM save_request")
    again = store.reconcile_managed(SPACE)
    assert again.last_capture == first.last_capture
    assert executor.rows(path, "SELECT * FROM save_request") == rows

    paused = store.pause_managed(SPACE, True)
    (work / "f").write_bytes(b"later edit")
    with ManagedCaptureStore.open(path, REPO) as writer:
        assert writer.reconcile_managed(SPACE) == paused
        assert writer.register_managed(SPACE) == paused
        writer.pause_managed(SPACE, False)
        later = writer.reconcile_managed(SPACE)
    assert (
        later.last_capture and later.last_capture.parent == first.last_capture.identity
    )
    with ManagedCaptureReader.open(path, REPO) as reader:
        assert reader.managed_spaces() == (SPACE,)
        assert reader.inspect_managed(SPACE) == later
        assert (
            reader.read_snapshot(later.last_capture.identity, max_file_bytes=100)[
                (b"f",)
            ].data
            == b"later edit"
        )


def test_blocked_observation_keeps_last_completed_save_and_recovers(space):
    store, path, work, _ = space
    store.register_managed(SPACE)
    (work / "f").write_bytes(b"last verified work")
    first = store.reconcile_managed(SPACE)
    os.mkfifo(work / "unsupported")
    (work / "f").write_bytes(b"unsaved later work")
    blocked = store.reconcile_managed(SPACE)
    assert blocked.failure is not None
    assert blocked.last_capture == first.last_capture
    assert executor.rows(path, "SELECT count(*) FROM save") == [(1,)]
    (work / "unsupported").unlink()
    recovered = store.reconcile_managed(SPACE)
    assert recovered.failure is None
    assert recovered.last_capture != first.last_capture


def test_input_read_retries_through_the_admitted_writer_for_a_hot_journal(
    space, monkeypatch
):
    store, _, work, _ = space
    store.register_managed(SPACE)
    (work / "file").write_bytes(b"fixture")
    actual = store._metadata._connection
    modes = []

    @contextmanager
    def journal(*, read_only=True):
        modes.append(read_only)
        if len(modes) == 1:
            assert read_only
            raise StoreError("RecoveryRequired", "hot attachment journal")
        with actual(read_only=read_only) as db:
            yield db

    monkeypatch.setattr(store._metadata, "_connection", journal)
    status = store.reconcile_managed(SPACE)
    assert modes[:2] == [True, False]
    assert status.failure is None and status.last_capture is not None


def test_prepared_restore_blocks_observation_and_other_space_can_save(
    space, tmp_path, monkeypatch
):
    store, path, work, attachment = space
    (work / "f").write_bytes(b"target")
    target = symlinks.save_sample(store, work, tmp_path / "target", b"target")
    (work / "f").write_bytes(b"source")
    symlinks.save_sample(store, work, tmp_path / "source", b"source")
    store.register_managed(SPACE)
    checked = store.reconcile_managed(SPACE)
    restoration = executor.stage(store, path, work, attachment, target, b"restore")
    restoration.prepare()

    other = WorkspaceId(b"b" * 16)
    from yeokcham.attachment_control import AttachmentToken

    store.register_workspace(other)
    store.attach(
        other,
        parent=work.parent,
        staging=tmp_path / "provision",
        leaf=b"independent",
        key=b"other",
        token=AttachmentToken(b"s" * 16),
    )
    store.register_managed(other)
    actual = managed_capture.observe_attached

    def guarded(claim, *args, **kwargs):
        assert claim.workspace == other
        return actual(claim, *args, **kwargs)

    monkeypatch.setattr(managed_capture, "observe_attached", guarded)
    blocked = store.reconcile_managed(SPACE)
    assert blocked.failure is not None and blocked.failure[0] == "Busy"
    assert blocked.last_capture == checked.last_capture
    (work.parent / "independent" / "f").write_bytes(b"independent edit")
    assert store.reconcile_managed(other).last_capture is not None


_WORKER = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId,WorkspaceId
from yeokcham.managed_capture import ManagedCaptureStore
with ManagedCaptureStore.open(Path(sys.argv[1]),RepositoryId(b'r'*32),timeout=5) as store:
    def stop(event):
        if event==sys.argv[2]:
            os.kill(os.getpid(),signal.SIGKILL)
    store._metadata.fault=stop
    store.reconcile_managed(WorkspaceId(b'w'*16))
"""


@pytest.mark.parametrize(
    "cut",
    (
        "managed-attempt-committed",
        "pending-committed",
        "objects-durable",
        "completion-committed",
    ),
)
def test_managed_capture_crash_retries_exact_request(space, cut):
    store, path, work, _ = space
    store.register_managed(SPACE)
    (work / "f").write_bytes(b"sample")
    worker = subprocess.run(
        [sys.executable, "-B", "-c", _WORKER, str(path), cut],
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert worker.returncode == -signal.SIGKILL, worker.stderr
    with ManagedCaptureStore.open(path, REPO) as writer:
        outcome = writer.reconcile_managed(SPACE)
        assert outcome.last_capture is not None and outcome.pending_key is None
    assert executor.rows(path, "SELECT count(*) FROM save") == [(1,)]
    assert executor.rows(path, "SELECT count(*) FROM save_request") == [(1,)]


def test_out_of_space_never_acknowledges_partial_capture(space, monkeypatch):
    store, path, work, _ = space
    store.register_managed(SPACE)
    (work / "f").write_bytes(b"old")
    before = store.reconcile_managed(SPACE)
    (work / "f").write_bytes(b"new")

    def full(*args):
        raise OSError(errno.ENOSPC, "fixture store is full")

    with monkeypatch.context() as patch:
        patch.setattr(store._metadata._files, "put", full)
        stalled = store.reconcile_managed(SPACE)
    assert stalled.failure is not None and stalled.failure[0] == "StorageFull"
    assert (
        stalled.last_capture == before.last_capture and stalled.pending_key is not None
    )
    assert executor.rows(
        path, "SELECT state FROM save_request ORDER BY expected_version"
    ) == [("completed",), ("pending",)]
    recovered = store.reconcile_managed(SPACE)
    assert recovered.last_capture != before.last_capture and recovered.failure is None


def test_fresh_profile_refuses_old_reader(space):
    from yeokcham.copy_out_recovery_store import CopyOutRecoveryReader

    _, path, _, _ = space
    with pytest.raises(StoreError, match="InvalidStore"):
        CopyOutRecoveryReader.open(path, REPO)


def test_managed_save_reuses_content_only_for_matching_bytes(space, monkeypatch):
    store, path, work, _ = space
    store.register_managed(SPACE)
    changed = work / "changed"
    retained = work / "retained"
    kept = bytes(range(251)) * 1200
    changed.write_bytes(b"before")
    retained.write_bytes(kept)
    first = store.reconcile_managed(SPACE)
    assert first.failure is None and first.last_capture is not None

    recorded = changed.stat()
    changed.write_bytes(b"edited")
    os.utime(changed, ns=(recorded.st_atime_ns, recorded.st_mtime_ns))
    retained.chmod(0o755)
    encoded = []
    actual = content.write_content

    def record(feeds, sink, *, expected_size=None):
        encoded.append(expected_size)
        return actual(feeds, sink, expected_size=expected_size)

    monkeypatch.setattr(content, "write_content", record)
    second = store.reconcile_managed(SPACE)
    assert second.failure is None and second.last_capture is not None
    assert second.last_capture.parent == first.last_capture.identity
    assert encoded == [len(b"edited")]
    with ManagedCaptureReader.open(path, REPO) as reader:
        tree = reader.read_snapshot(
            second.last_capture.identity, max_file_bytes=len(kept)
        )
    assert tree[(b"changed",)].data == b"edited"
    assert tree[(b"retained",)].data == kept
    assert tree[(b"retained",)].mode is content.Mode.EXECUTABLE


@pytest.mark.parametrize("edit_during_retry", [False, True])
def test_managed_save_rebuilds_a_missing_cached_chunk_under_the_same_request(
    space, edit_during_retry
):
    store, path, work, _ = space
    store.register_managed(SPACE)
    kept = bytes(range(251)) * 1200
    (work / "uncached").write_bytes(b"first")
    (work / "retained").write_bytes(kept)
    captured = store.reconcile_managed(SPACE)
    assert captured.failure is None and captured.last_capture is not None
    objects = {}
    manifest = content.write_content(
        (kept,), objects.__setitem__, expected_size=len(kept)
    )
    assert len(objects) > 1
    chunk, frame = next(
        (oid, raw) for oid, raw in objects.items() if oid.raw != manifest.raw
    )
    missing = path / "objects" / chunk.hex()
    missing.unlink()

    edited = work / "uncached"
    edited.write_bytes(b"second")
    observations = 0

    def source_changed(_):
        nonlocal observations
        observations += 1
        if edit_during_retry and observations == 1:
            edited.write_bytes(b"third")

    repaired = store.reconcile_managed(SPACE, on_observed=source_changed)
    assert observations == 2
    if edit_during_retry:
        assert repaired.last_capture == captured.last_capture
        assert (
            repaired.failure is not None and repaired.failure[0] == "RecoveryRequired"
        )
        assert repaired.pending_key is not None
        assert executor.rows(path, "SELECT count(*) FROM save") == [(1,)]
        assert edited.read_bytes() == b"third"
        edited.write_bytes(b"second")
        repaired = store.reconcile_managed(SPACE)
    assert repaired.failure is None and repaired.last_capture is not None
    assert repaired.last_capture.parent == captured.last_capture.identity
    assert executor.rows(path, "SELECT count(*) FROM save_request") == [(2,)]
    assert missing.read_bytes() == frame
    with ManagedCaptureReader.open(path, REPO) as reader:
        tree = reader.read_snapshot(
            repaired.last_capture.identity, max_file_bytes=len(kept)
        )
    assert tree[(b"uncached",)].data == b"second"
    assert tree[(b"retained",)].data == kept


def test_managed_save_reuses_chunk_boundaries_and_checks_resolved_bytes(
    space, monkeypatch
):
    store, path, work, _ = space
    store.register_managed(SPACE)
    asset = bytes(range(251)) * 1200
    frames = {}
    manifest = content.write_content(
        (asset,), frames.__setitem__, expected_size=len(asset)
    )
    (work / "asset.bin").write_bytes(asset)
    first = store.reconcile_managed(SPACE)
    assert first.failure is None and first.last_capture is not None

    def unexpected_walk(_):
        pytest.fail("the retained manifest already proved its chunk boundaries")

    (work / "notes").write_bytes(b"small edit")
    with monkeypatch.context() as patch:
        patch.setattr(content, "chunk_bytes", unexpected_walk)
        second = store.reconcile_managed(SPACE)
        assert second.failure is None and second.last_capture is not None
        assert second.last_capture.parent == first.last_capture.identity

    chunk, frame = next(
        (oid, raw) for oid, raw in frames.items() if oid.raw != manifest.raw
    )
    stored = path / "objects" / chunk.hex()
    stored.chmod(0o600)
    stored.write_bytes(frame[:-1] + bytes([frame[-1] ^ 1]))
    stored.chmod(0o400)
    (work / "notes").write_bytes(b"another edit")
    blocked = store.reconcile_managed(SPACE)
    assert blocked.failure is not None and blocked.failure[0] == str(Code.INTEGRITY)
    assert blocked.last_capture == second.last_capture
    assert executor.rows(path, "SELECT count(*) FROM save") == [(2,)]


@pytest.mark.parametrize(
    "failed_at", ("existing-object-synced", "existing-object-dir-synced")
)
def test_reused_object_must_sync_before_managed_save_can_commit(space, failed_at):
    store, path, work, _ = space
    store.register_managed(SPACE)
    (work / "changed").write_bytes(b"before")
    (work / "retained").write_bytes(b"reuse exact bytes")
    first = store.reconcile_managed(SPACE)
    (work / "changed").write_bytes(b"after")
    events = []

    def fail(event):
        events.append(event)
        if event == failed_at:
            raise OSError(errno.EIO, "fixture existing-object sync")

    store._metadata.fault = fail
    failed = store.reconcile_managed(SPACE)
    store._metadata.fault = None
    assert failed.failure is not None and failed.failure[0] == "StorageIO"
    assert failed.last_capture == first.last_capture and failed.pending_key is not None
    assert failed_at in events and "completion-committed" not in events
    assert executor.rows(path, "SELECT count(*) FROM save") == [(1,)]

    events.clear()
    store._metadata.fault = events.append
    final = store.reconcile_managed(SPACE)
    store._metadata.fault = None
    assert final.failure is None and final.last_capture is not None
    assert final.last_capture.identity.sequence == 1
    assert events.count("existing-object-synced") >= 1
    assert events.count("existing-object-dir-synced") == 1
    assert max(
        i for i, event in enumerate(events) if event == "existing-object-synced"
    ) < events.index("existing-object-dir-synced")
    assert events.index("existing-object-dir-synced") < events.index(
        "completion-committed"
    )
    assert events.count("temp-created") <= 3
    with ManagedCaptureReader.open(path, REPO) as reader:
        tree = reader.read_snapshot(final.last_capture.identity, max_file_bytes=100)
        assert tree[(b"changed",)].data == b"after"
        assert tree[(b"retained",)].data == b"reuse exact bytes"


def test_managed_save_verifies_reused_bytes_after_the_object_directory_sync(space):
    store, path, work, _ = space
    store.register_managed(SPACE)
    retained = b"reused immutable content"
    (work / "retained").write_bytes(retained)
    first = store.reconcile_managed(SPACE)
    (work / "changed").write_bytes(b"new working file")
    identity = content.write_content(
        (retained,), lambda *_: None, expected_size=len(retained)
    )
    stored = path / "objects" / identity.hex()
    frame = stored.read_bytes()
    original_mode = stat.S_IMODE(stored.stat().st_mode)

    def write_fixture_bytes(raw):
        stored.chmod(original_mode | stat.S_IWUSR)
        try:
            stored.write_bytes(raw)
        finally:
            stored.chmod(original_mode)

    def corrupt(event):
        if event == "existing-object-dir-synced":
            write_fixture_bytes(frame[:-1] + bytes([frame[-1] ^ 1]))

    store._metadata.fault = corrupt
    try:
        blocked = store.reconcile_managed(SPACE)
    finally:
        store._metadata.fault = None
        write_fixture_bytes(frame)
    assert blocked.failure is not None and blocked.failure[0] == str(Code.INTEGRITY)
    assert (
        blocked.last_capture == first.last_capture and blocked.pending_key is not None
    )
    assert executor.rows(path, "SELECT count(*) FROM save") == [(1,)]

    repaired = store.reconcile_managed(SPACE)
    assert repaired.failure is None and repaired.last_capture is not None
    assert repaired.last_capture.identity.sequence == 1
    with ManagedCaptureReader.open(path, REPO) as reader:
        tree = reader.read_snapshot(repaired.last_capture.identity, max_file_bytes=100)
        assert tree[(b"retained",)].data == retained
        assert tree[(b"changed",)].data == b"new working file"
