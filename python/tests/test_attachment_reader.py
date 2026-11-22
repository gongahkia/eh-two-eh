"""Independent M2.3B.2 fixtures consumed by the read-only attachment reader."""

import fcntl
import importlib
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from yeokcham import _attachment_linux
from yeokcham.attachment_reader import AttachmentReader, Placement, RecordedPhase
from yeokcham.detached_store import DetachedStore
from yeokcham.errors import Code, ContentError
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.object_files import StoreError

PROBES = Path(__file__).resolve().parent / "native_qualification"
REPO = RepositoryId(b"r" * 32)
SPACE = WorkspaceId(b"w" * 16)


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    native = tmp_path_factory.mktemp("attachment-binaries")
    library, handle = native / "native.so", native / "descriptor"
    for source, target, flags in (
        ("probe_linux.c", library, ["-shared", "-fPIC"]),
        ("attachment_descriptor_probe.c", handle, []),
    ):
        subprocess.run(
            [
                "cc",
                "-Wall",
                "-Wextra",
                "-Werror",
                *flags,
                PROBES / source,
                "-o",
                target,
            ],
            check=True,
            timeout=30,
        )
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(PROBES))
        yield (
            importlib.import_module("persistent_attachment_reference"),
            library,
            handle,
        )


@pytest.fixture
def fixture(tmp_path, probe):
    reference, library, handle = probe
    return reference.Fixture(tmp_path, library, handle)


def prepare(job):
    (job.store / "locks" / "metadata-access").touch(mode=0o600, exist_ok=False)
    return job


def files(path):
    return {p.relative_to(path): p.read_bytes() for p in path.rglob("*") if p.is_file()}


def test_raw_activation_is_historical_and_native_placement_is_separate(fixture):
    job, _ = fixture.same_space("raw-activation")
    prepare(job)
    assert job.run("published").returncode == 73
    with closing(
        sqlite3.connect(job.store / "metadata.sqlite3", autocommit=True)
    ) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("INSERT INTO attachment_active SELECT claim,id FROM attachment_seal")

    before = files(job.store)
    with AttachmentReader.open(job.store, REPO) as reader:
        evidence = reader.inspect_claim(SPACE)
        assert evidence.phase is RecordedPhase.ACTIVATION
        assert evidence.claim.token.raw == job.token
        assert evidence.claim.request == job.request
        assert evidence.claim.leaf == job.leaf
        assert (
            evidence.seal.marker
            == (job.live / ".yeokcham-v2/attachment.cbor").read_bytes()
        )
        assert reader.inspect_placement(SPACE) is Placement.DESTINATION
        history = reader.history(SPACE)
        assert len(history) == 1
        assert reader.inspect_request(SPACE, b"history").closure == "verified"
        assert reader.inspect_draft(SPACE, b"draft").target == history[0]
        assert tuple(reader.read_snapshot(history[0].identity)) == ((b"f",),)
    assert files(job.store) == before


@pytest.mark.parametrize("changed", ["boot", "mount", "location", "marker"])
def test_native_mismatch_keeps_history_available(fixture, monkeypatch, changed):
    job, _ = fixture.same_space("native-mismatch")
    prepare(job)
    assert job.run("normal").returncode == 0
    before = files(job.store)
    with AttachmentReader.open(job.store, REPO) as reader:
        if changed == "boot":
            monkeypatch.setattr(_attachment_linux, "boot_id", lambda: bytes(16))
            expected = Placement.RECOVERY_REQUIRED
        elif changed == "mount":
            monkeypatch.setattr(_attachment_linux, "_mount_bytes", lambda _: bytes(8))
            expected = Placement.RECOVERY_REQUIRED
        elif changed == "location":
            job.live.rename(job.live.with_name("moved"))
            expected = Placement.CHANGED_LOCATION
        else:
            marker = job.live / ".yeokcham-v2/attachment.cbor"
            marker.rename(job.parent / "original-marker")
            marker.write_bytes((job.parent / "original-marker").read_bytes())
            marker.chmod(0o400)
            expected = Placement.FOREIGN_OR_SUBSTITUTED

        assert reader.inspect_placement(SPACE) is expected
        assert reader.inspect_claim(SPACE).phase is RecordedPhase.ACTIVATION
        assert len(reader.history(SPACE)) == 1
        assert reader.inspect_draft(SPACE, b"draft") is not None
    assert files(job.store) == before


def test_native_stage_and_claim_only(fixture):
    job = prepare(fixture.job("stage"))
    assert job.run("before-publication").returncode == 73
    with AttachmentReader.open(job.store, REPO) as reader:
        assert reader.inspect_claim(SPACE).phase is RecordedPhase.SEALED
        assert reader.inspect_placement(SPACE) is Placement.STAGING
        assert reader.inspect_claim(WorkspaceId(b"P" * 16)) is None
        assert reader.inspect_placement(WorkspaceId(b"P" * 16)) is Placement.NO_CLAIM
    pending = prepare(fixture.job("pending"))
    assert pending.run("claim-committed").returncode == 73
    with AttachmentReader.open(pending.store, REPO) as reader:
        assert reader.inspect_claim(SPACE).phase is RecordedPhase.CLAIM
        assert reader.inspect_placement(SPACE) is Placement.NO_SEAL


def test_marker_symlink_refuses_native_placement(fixture):
    job = prepare(fixture.job("marker-symlink"))
    assert job.run("normal").returncode == 0
    marker = job.live / ".yeokcham-v2/attachment.cbor"
    original = job.parent / "untouched-marker"
    marker.rename(original)
    marker.symlink_to(original)
    with AttachmentReader.open(job.store, REPO) as reader:
        assert reader.inspect_placement(SPACE) is Placement.FOREIGN_OR_SUBSTITUTED
        assert reader.inspect_claim(SPACE).phase is RecordedPhase.ACTIVATION
    assert marker.is_symlink() and original.is_file()


@pytest.mark.parametrize("kind", ["profile", "schema", "repo", "journal", "wal", "shm"])
def test_store_admission_refuses_unqualified_database(fixture, kind):
    job = prepare(fixture.job("admission"))
    repo = REPO
    if kind == "profile":
        format_path = job.store / "FORMAT"
        format_path.chmod(0o600)
        format_path.write_bytes(format_path.read_bytes().replace(b"-v1", b"-v9"))
        format_path.chmod(0o400)
    elif kind == "schema":
        with closing(sqlite3.connect(job.store / "metadata.sqlite3")) as db:
            db.execute("CREATE TABLE unknown(value INTEGER)")
    elif kind == "repo":
        repo = RepositoryId(bytes(32))
    else:
        (job.store / ("metadata.sqlite3-" + kind)).write_bytes(b"retain")
    before = files(job.store)
    with pytest.raises(StoreError) as refusal:
        AttachmentReader.open(job.store, repo)
    assert refusal.value.code == {
        "repo": "IdentityMismatch",
        "journal": "RecoveryRequired",
        "wal": "RecoveryRequired",
        "shm": "RecoveryRequired",
    }.get(kind, "InvalidStore")
    assert files(job.store) == before


def test_attached_and_detached_readers_refuse_each_others_profiles(fixture, tmp_path):
    job = prepare(fixture.job("attached"))
    with pytest.raises(StoreError, match="InvalidStore"):
        DetachedStore.open(job.store, REPO, read_only=True)
    path = tmp_path / "detached"
    with DetachedStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
    before = files(path)
    with pytest.raises(StoreError, match="InvalidStore"):
        AttachmentReader.open(path, REPO)
    with DetachedStore.open(path, REPO, read_only=True) as store:
        assert store.history(SPACE) == ()
    assert files(path) == before


def test_snapshot_uses_metadata_lease_and_refuses_database_replacement(fixture):
    job = prepare(fixture.job("lease"))
    with AttachmentReader.open(job.store, REPO, timeout=0) as reader:
        with (job.store / "locks" / "metadata-access").open("rb") as gate:
            fcntl.flock(gate, fcntl.LOCK_SH | fcntl.LOCK_NB)
            with pytest.raises(StoreError, match="Busy"):
                reader.history(SPACE)
        path = job.store / "metadata.sqlite3"
        original = job.store / "original-db"
        path.rename(original)
        path.write_bytes(original.read_bytes())
        path.chmod(0o600)
        with pytest.raises(StoreError, match="InvalidStore"):
            reader.history(SPACE)


def test_attachment_reader_never_opens_on_disk_sqlite(fixture, monkeypatch):
    job = prepare(fixture.job("pinned"))
    connect = sqlite3.connect

    def only_memory(database, *args, **kwargs):
        assert os.fspath(database) == ":memory:"
        return connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", only_memory)
    with AttachmentReader.open(job.store, REPO) as reader:
        assert reader.history(SPACE) == ()


def test_snapshot_size_cap_refuses_before_deserialization(fixture):
    job = prepare(fixture.job("size-cap"))
    database = job.store / "metadata.sqlite3"
    with database.open("r+b") as file:
        file.truncate(64 * 1024 * 1024 + 1)
    with pytest.raises(ContentError) as refusal:
        AttachmentReader.open(job.store, REPO)
    assert refusal.value.code is Code.RESOURCE_LIMIT
    assert database.stat().st_size == 64 * 1024 * 1024 + 1


def test_new_dangling_activation_refuses_instead_of_reporting_pending(fixture):
    job = prepare(fixture.job("dangling-activation"))
    assert job.run("claim-committed").returncode == 73
    with AttachmentReader.open(job.store, REPO) as reader:
        assert reader.inspect_claim(SPACE).phase is RecordedPhase.CLAIM
        with closing(
            sqlite3.connect(job.store / "metadata.sqlite3", autocommit=True)
        ) as db:
            db.execute(
                "INSERT INTO attachment_active SELECT id,zeroblob(32) FROM attachment_claim"
            )
        with pytest.raises(StoreError, match="InvalidStore"):
            reader.inspect_claim(SPACE)


@pytest.mark.parametrize("damage", ["token", "parent", "wire", "marker", "root"])
def test_sql_projection_mismatch_refuses_claim_and_preserves_history(fixture, damage):
    job, _ = fixture.same_space("bad-projection")
    prepare(job)
    assert job.run("normal").returncode == 0
    table, column, value = {
        "token": ("attachment_claim", "token", bytes(16)),
        "parent": ("attachment_claim", "parent", b"wrong"),
        "wire": ("attachment_claim", "wire", b"\x80"),
        "marker": ("attachment_seal", "marker", b"\x80"),
        "root": ("attachment_seal", "root", b"\x80"),
    }[damage]
    with closing(
        sqlite3.connect(job.store / "metadata.sqlite3", autocommit=True)
    ) as db:
        trigger = f"{table}_update"
        sql = db.execute(
            "SELECT sql FROM sqlite_schema WHERE name=?", (trigger,)
        ).fetchone()[0]
        db.execute("BEGIN IMMEDIATE")
        db.execute(f"DROP TRIGGER {trigger}")
        db.execute(f"UPDATE {table} SET {column}=?", (value,))
        db.execute(sql)
        db.execute("COMMIT")
    before = files(job.store)
    with AttachmentReader.open(job.store, REPO) as reader:
        with pytest.raises(StoreError, match="InvalidStore"):
            reader.inspect_claim(SPACE)
        assert len(reader.history(SPACE)) == 1
    assert files(job.store) == before
