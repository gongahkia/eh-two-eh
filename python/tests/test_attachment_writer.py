"""Writable attachment tests against independently provisioned native fixtures."""

import errno
import importlib
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
import test_attachment_reader as reader_fixtures
from yeokcham import attachment_writer
from yeokcham.attachment_control import AttachmentToken
from yeokcham.attachment_reader import AttachmentReader, RecordedPhase
from yeokcham.attachment_writer import AttachmentWriter
from yeokcham.attachment_writer import linux as writer_linux
from yeokcham.object_files import StoreError

REPO, SPACE = reader_fixtures.REPO, reader_fixtures.SPACE
fixture, probe = reader_fixtures.fixture, reader_fixtures.probe
prepare = reader_fixtures.prepare


def raw(job):
    return sqlite3.connect(job.store / "metadata.sqlite3", autocommit=True)


def active_rows(job):
    with closing(raw(job)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        return db.execute("SELECT claim,seal FROM attachment_active").fetchall()


def install(job, *, raw_activation=False):
    prepare(job)
    stopped = job.run("published")
    assert stopped.returncode == 73, stopped.stderr
    if raw_activation:
        with closing(raw(job)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute(
                "INSERT INTO attachment_active SELECT claim,id FROM attachment_seal"
            )
    return job


def retry(writer, job):
    return writer.resume(SPACE, key=job.request, token=AttachmentToken(job.token))


def trace_sync(monkeypatch, paths, *, fail=None):
    calls = []
    fsync = os.fsync

    def sync(fd):
        path = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if path in paths:
            calls.append(path)
            if path == fail:
                raise OSError(errno.EIO, "attachment fixture parent sync")
        fsync(fd)

    monkeypatch.setattr(os, "fsync", sync)
    return calls


@pytest.mark.parametrize("raw_activation", [False, True])
def test_original_token_resyncs_even_with_recorded_activation(
    fixture, monkeypatch, raw_activation
):
    job, _ = fixture.same_space("installed")
    install(job, raw_activation=raw_activation)
    live = job.live.stat()
    before = active_rows(job)
    with AttachmentReader.open(job.store, REPO) as reader:
        original_save = reader.history(SPACE)
        original_draft = reader.inspect_draft(SPACE, b"draft")
        claim = reader.inspect_claim(SPACE)

    with AttachmentWriter.open(job.store, REPO) as writer:
        calls = trace_sync(monkeypatch, {job.staging, job.parent})
        result = retry(writer, job)
        assert calls == [job.staging, job.parent]
        assert result.claim == claim.claim.identity
        assert result.seal == claim.seal.identity
        calls.clear()
        assert retry(writer, job) == result
        assert calls == [job.staging, job.parent]
    assert job.live.stat().st_ino == live.st_ino
    assert active_rows(job) == [(result.claim.raw, result.seal.raw)]
    assert not before or before == active_rows(job)
    with AttachmentReader.open(job.store, REPO) as reader:
        assert reader.inspect_claim(SPACE).phase is RecordedPhase.ACTIVATION
        assert reader.history(SPACE) == original_save
        assert reader.inspect_draft(SPACE, b"draft") == original_draft


@pytest.mark.parametrize("parent", ["staging", "parent"])
def test_parent_sync_failure_requires_retry_and_keeps_sql_pending(
    fixture, monkeypatch, parent
):
    job = install(fixture.job("uncertain"))
    with AttachmentWriter.open(job.store, REPO) as writer:
        with monkeypatch.context() as scoped:
            trace_sync(scoped, {job.staging, job.parent}, fail=getattr(job, parent))
            with pytest.raises(StoreError, match="RecoveryRequired"):
                retry(writer, job)
        assert active_rows(job) == []
        assert job.live.is_dir()
        assert retry(writer, job).claim.raw == active_rows(job)[0][0]


@pytest.mark.parametrize("change", ["key", "token", "contents", "marker", "location"])
def test_refused_retry_neither_syncs_nor_changes_existing_activation(
    fixture, monkeypatch, change
):
    job = install(fixture.job("refused"), raw_activation=True)
    key, token = job.request, AttachmentToken(job.token)
    if change == "key":
        key = b"other"
    elif change == "token":
        token = AttachmentToken(bytes(16))
    elif change == "contents":
        (job.live / ".git").write_bytes(b"ordinary data")
    elif change == "marker":
        marker = job.live / ".yeokcham-v2/attachment.cbor"
        original = job.parent / "original-marker"
        marker.rename(original)
        marker.write_bytes(original.read_bytes())
        marker.chmod(0o400)
    else:
        job.live.rename(job.parent / "moved")
    before = reader_fixtures.files(job.store)
    with AttachmentWriter.open(job.store, REPO) as writer:
        calls = trace_sync(monkeypatch, {job.staging, job.parent})
        code = "RequestMismatch" if change in {"key", "token"} else "RecoveryRequired"
        with pytest.raises(StoreError, match=code):
            writer.resume(SPACE, key=key, token=token)
        assert calls == []
    after = reader_fixtures.files(job.store)
    assert before[Path("metadata.sqlite3")] == after[Path("metadata.sqlite3")]
    if change == "contents":
        assert (job.live / ".git").read_bytes() == b"ordinary data"


@pytest.mark.parametrize("damage", ["schema", "format", "journal-link", "wal"])
def test_writable_admission_refuses_before_opening_on_disk_sqlite(
    fixture, monkeypatch, damage
):
    job = prepare(fixture.job("wrong-admission"))
    if damage == "schema":
        with closing(raw(job)) as db:
            db.execute("CREATE TABLE unknown(value INTEGER)")
    elif damage == "format":
        marker = job.store / "FORMAT"
        marker.chmod(0o600)
        marker.write_bytes(marker.read_bytes().replace(b"-v1", b"-v9"))
        marker.chmod(0o400)
    elif damage == "journal-link":
        (job.store / "metadata.sqlite3-journal").symlink_to(job.store / "FORMAT")
    else:
        (job.store / "metadata.sqlite3-wal").write_bytes(b"retain")
    before = reader_fixtures.files(job.store)
    connect = sqlite3.connect

    def no_disk(database, *args, **kwargs):
        assert os.fspath(database) == ":memory:"
        return connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", no_disk)
    code = "InvalidStore" if damage in {"schema", "format"} else "RecoveryRequired"
    with pytest.raises(StoreError, match=code):
        AttachmentWriter.open(job.store, REPO)
    assert reader_fixtures.files(job.store) == before


def test_sqlite_cannot_grow_past_the_admitted_metadata_image(tmp_path, monkeypatch):
    store = tmp_path / "metadata-cap"
    with AttachmentWriter.initialize(store, REPO) as writer:
        writer.register_workspace(SPACE)
        primary = store / "metadata.sqlite3"
        cap = primary.stat().st_size
        monkeypatch.setattr(attachment_writer, "MAX_METADATA_BYTES", cap)
        with writer._metadata._connection(read_only=False) as db:
            assert (
                db.execute("PRAGMA max_page_count").fetchone()
                == db.execute("PRAGMA page_count").fetchone()
            )
            with pytest.raises(sqlite3.OperationalError) as refusal:
                db.execute(
                    "WITH RECURSIVE rows(x) AS (VALUES(1) UNION ALL "
                    "SELECT x+1 FROM rows WHERE x<8192) "
                    "INSERT INTO space(id) SELECT randomblob(16) FROM rows"
                )
            assert refusal.value.sqlite_errorcode == sqlite3.SQLITE_FULL
        assert primary.stat().st_size == cap
    with AttachmentReader.open(store, REPO) as reader:
        assert reader.history(SPACE) == ()


@pytest.fixture
def fault_library(tmp_path, probe):
    library = tmp_path / "commit-fault.so"
    importlib.import_module("persistent_attachment_boundaries").compile_faults(library)
    return library


def retry_command(job, *, lost_response=False):
    worker = """
import os, sys
from pathlib import Path
from yeokcham.attachment_control import AttachmentToken
from yeokcham.attachment_writer import AttachmentWriter
from yeokcham.identities import RepositoryId, WorkspaceId
with AttachmentWriter.open(Path(sys.argv[1]), RepositoryId(b'r' * 32), timeout=5) as writer:
    result = writer.resume(WorkspaceId.from_hex(sys.argv[5]), key=bytes.fromhex(sys.argv[2]),
                           token=AttachmentToken.from_hex(sys.argv[3]))
    if sys.argv[4] == 'lost':
        os._exit(73)
    print(result.claim.hex(), result.seal.hex())
"""
    return [
        sys.executable,
        "-B",
        "-c",
        worker,
        str(job.store),
        job.request.hex(),
        job.token.hex(),
        "lost" if lost_response else "normal",
        job.space.hex(),
    ]


@pytest.mark.parametrize("suffix", ["-journal", ""])
def test_actual_rollback_recovery_after_sigkill_during_activation(
    fixture, fault_library, suffix
):
    job = install(fixture.job("activation-commit"))
    env = {
        **os.environ,
        "LD_PRELOAD": str(fault_library),
        "M1B1_FAULT_FILE": str(job.store / ("metadata.sqlite3" + suffix)),
        "M1B1_FAULT_MODE": "kill-sync",
    }
    child = subprocess.run(
        retry_command(job), capture_output=True, timeout=30, check=False, env=env
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    assert b"SIGKILL at SQLite sync" in child.stderr
    journal = job.store / "metadata.sqlite3-journal"
    before = journal.read_bytes()
    with pytest.raises(StoreError, match="RecoveryRequired"):
        AttachmentReader.open(job.store, REPO)
    assert journal.read_bytes() == before
    with AttachmentWriter.open(job.store, REPO) as writer:
        assert writer._metadata.workspace(SPACE).cursor is None
        assert active_rows(job) == []
        result = retry(writer, job)
    assert active_rows(job) == [(result.claim.raw, result.seal.raw)]
    assert not journal.exists()


def test_lost_response_then_competing_original_token_retries(fixture):
    job = install(fixture.job("response-lost"))
    lost = subprocess.run(
        retry_command(job, lost_response=True),
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert lost.returncode == 73 and not lost.stdout, lost.stderr
    recorded = active_rows(job)
    assert len(recorded) == 1
    command = retry_command(job)
    with (
        subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as first,
        subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as second,
    ):
        for process in (first, second):
            stdout, stderr = process.communicate(timeout=20)
            assert process.returncode == 0, stderr
            assert stdout.decode().split() == [item.hex() for item in recorded[0]]
    assert active_rows(job) == recorded


def new_dirs(tmp_path):
    parent, stage = tmp_path / "destination", tmp_path / "staging"
    parent.mkdir(mode=0o700)
    stage.mkdir(mode=0o700)
    return parent, stage


def test_fresh_store_attaches_absent_child_and_replays_exact_claim(tmp_path):
    parent, stage = new_dirs(tmp_path)
    store_path = tmp_path / "attached-store"
    token = AttachmentToken(os.urandom(16))
    with AttachmentWriter.initialize(store_path, REPO) as writer:
        writer.register_workspace(SPACE)
        initial = writer.attach(
            SPACE,
            parent=parent,
            staging=stage,
            leaf=b"report",
            key=b"open",
            token=token,
        )
        assert writer.resume(SPACE, key=b"open", token=token) == initial
        assert (
            writer.attach(
                SPACE,
                parent=parent,
                staging=stage,
                leaf=b"report",
                key=b"open",
                token=token,
            )
            == initial
        )
        with pytest.raises(StoreError, match="RequestMismatch"):
            writer.attach(
                SPACE,
                parent=parent,
                staging=stage,
                leaf=b"other",
                key=b"open",
                token=token,
            )
    assert [entry.name for entry in (parent / "report").iterdir()] == [".yeokcham-v2"]
    assert list(stage.iterdir()) == []
    with AttachmentReader.open(store_path, REPO) as reader:
        assert reader.history(SPACE) == ()
        assert reader.inspect_claim(SPACE).phase is RecordedPhase.ACTIVATION


def test_fresh_attach_refuses_occupied_destination_without_claim(tmp_path):
    parent, stage = new_dirs(tmp_path)
    ordinary = parent / "existing"
    ordinary.mkdir()
    (ordinary / "report").write_bytes(b"preserve")
    store = tmp_path / "new-store"
    with AttachmentWriter.initialize(store, REPO) as writer:
        writer.register_workspace(SPACE)
        with pytest.raises(StoreError, match="RecoveryRequired"):
            writer.attach(
                SPACE,
                parent=parent,
                staging=stage,
                leaf=b"existing",
                key=b"occupied",
                token=AttachmentToken(os.urandom(16)),
            )
    assert (ordinary / "report").read_bytes() == b"preserve"
    assert list(stage.iterdir()) == []
    with AttachmentReader.open(store, REPO) as reader:
        assert reader.inspect_claim(SPACE) is None


def test_original_token_can_restart_from_durable_claim_without_stage(fixture):
    job = prepare(fixture.job("claim-only"))
    assert job.run("claim-committed").returncode == 73
    assert not job.stage.exists() and not job.live.exists()
    with AttachmentWriter.open(job.store, REPO) as writer:
        receipt = retry(writer, job)
    assert job.live.is_dir() and not job.stage.exists()
    assert active_rows(job) == [(receipt.claim.raw, receipt.seal.raw)]


def test_uncertain_partial_stage_refuses_and_keeps_original_files(fixture):
    job = prepare(fixture.job("partial-stage"))
    assert job.run("marker-created").returncode == 73
    before = reader_fixtures.files(job.stage)
    with (
        AttachmentWriter.open(job.store, REPO) as writer,
        pytest.raises(StoreError, match="RecoveryRequired"),
    ):
        retry(writer, job)
    assert not job.live.exists()
    assert reader_fixtures.files(job.stage) == before
    assert active_rows(job) == []


def test_cross_store_original_tokens_race_without_replacing_winner(fixture):
    first, second = fixture.pair("sealed-race", False)
    for job in (first, second):
        prepare(job)
        assert job.run("before-publication").returncode == 73
    commands = [retry_command(job) for job in (first, second)]
    with (
        subprocess.Popen(
            commands[0], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as a,
        subprocess.Popen(
            commands[1], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as b,
    ):
        outputs = [proc.communicate(timeout=20) for proc in (a, b)]
        results = [
            (proc.returncode, output)
            for proc, output in zip((a, b), outputs, strict=True)
        ]
    assert sorted(code for code, _ in results) == [0, 1], results
    winner, loser = (first, second) if results[0][0] == 0 else (second, first)
    assert len(active_rows(winner)) == 1 and active_rows(loser) == []
    assert winner.live.is_dir() and not winner.stage.exists()
    assert loser.stage.is_dir()


def test_native_noreplace_preserves_destination_arriving_after_precheck(
    fixture, monkeypatch
):
    job = prepare(fixture.job("late-arrival"))
    assert job.run("before-publication").returncode == 73
    rename = writer_linux._LIBC.renameat2
    calls = []

    def race(source, stage, destination, leaf, flags):
        calls.append(flags)
        os.mkdir(leaf, dir_fd=destination)
        (job.live / "foreign").write_bytes(b"keep")
        return rename(source, stage, destination, leaf, flags)

    monkeypatch.setattr(writer_linux._LIBC, "renameat2", race)
    with (
        AttachmentWriter.open(job.store, REPO) as writer,
        pytest.raises(StoreError, match="RecoveryRequired"),
    ):
        retry(writer, job)
    assert calls == [1]
    assert (job.live / "foreign").read_bytes() == b"keep"
    assert job.stage.is_dir()
    assert active_rows(job) == []


def test_fresh_writer_killed_after_publication_reopens_with_original_token(
    tmp_path,
    fault_library,
):
    parent, stage = new_dirs(tmp_path)
    path = tmp_path / "native-crash-store"
    token = AttachmentToken(os.urandom(16))
    with AttachmentWriter.initialize(path, REPO) as writer:
        writer.register_workspace(SPACE)
    worker = """
import sys
from pathlib import Path
from yeokcham.attachment_control import AttachmentToken
from yeokcham.attachment_writer import AttachmentWriter
from yeokcham.identities import RepositoryId, WorkspaceId
store, parent, stage = map(Path, sys.argv[1:4])
with AttachmentWriter.open(store, RepositoryId(b'r' * 32)) as writer:
    writer.attach(WorkspaceId(b'w' * 16), parent=parent, staging=stage, leaf=b'fresh',
                  key=b'first', token=AttachmentToken.from_hex(sys.argv[4]))
"""
    child = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            worker,
            str(path),
            str(parent),
            str(stage),
            token.hex(),
        ],
        capture_output=True,
        timeout=30,
        check=False,
        env={
            **os.environ,
            "LD_PRELOAD": str(fault_library),
            "M1B1_FAULT_FILE": str(parent),
            "M1B1_FAULT_MODE": "kill-sync",
        },
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    assert (parent / "fresh").is_dir() and list(stage.iterdir()) == []
    with AttachmentReader.open(path, REPO) as reader:
        pending = reader.inspect_claim(SPACE)
        assert pending.phase is RecordedPhase.SEALED and pending.claim.token == token
    with AttachmentWriter.open(path, REPO) as writer:
        receipt = writer.resume(SPACE, key=b"first", token=token)
    assert (
        receipt.claim == pending.claim.identity
        and receipt.seal == pending.seal.identity
    )
