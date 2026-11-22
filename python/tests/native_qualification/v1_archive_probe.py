"""Read-only v1 archive and process fence witnesses on disposable stores."""

import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from fresh_v2_probe import (
    Refusal,
    admit,
    connection,
    flush_dir,
    initialize,
    rejected,
    request_digest,
    store_files,
)
from native_probe import guard_root, proceed, receive
from operation_sql_probe import crash_sql, records, seed_store
from operation_vectors import REPO, SPACE
from yeokcham import content
from yeokcham.errors import Code, ContentError
from yeokcham.identities import RepositoryId, SnapshotId, WorkspaceId
from yeokcham.object_files import StoreError
from yeokcham.private_schema import APPLICATION_ID, expected_schema, schema_rows
from yeokcham.private_store import MARKER, PrivateStore, _check_history

SIDE_FILES = (
    "metadata.sqlite3-journal",
    "metadata.sqlite3-wal",
    "metadata.sqlite3-shm",
)


def metadata(root: Path) -> Path:
    return root / "metadata.sqlite3"


def sql(root: Path, mode: str) -> sqlite3.Connection:
    return sqlite3.connect(
        metadata(root).as_uri() + f"?mode={mode}&vfs=unix", uri=True, autocommit=True
    )


def digest(path: Path) -> bytes:
    return hashlib.sha256(path.read_bytes()).digest()


def change_mode(root: Path) -> None:
    db = metadata(root)
    fd = os.open(db, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fchmod(fd, 0o400)
        os.fsync(fd)
    finally:
        os.close(fd)
    flush_dir(root)


def admission_file(
    parent: int, name: str, mode: int, count: int
) -> tuple[os.stat_result, bytes]:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != mode
        ):
            raise Refusal("InvalidStore")
        return info, os.read(fd, count)
    finally:
        os.close(fd)


def clean(directory_fd: int) -> None:
    for name in SIDE_FILES:
        try:
            os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise Refusal("RecoveryRequired")


def inspect_archive(
    root: Path, repo: bytes
) -> tuple[dict[str, list[tuple[object, ...]]], list[str]]:
    expected = MARKER + repo.hex().encode() + b"\n"
    with (
        store_files(root) as files,
        files.locked("publication", read_only=True),
        files.locked("metadata-access", exclusive=True, read_only=True),
    ):
        clean(files.root)
        _, marker = admission_file(files.root, "FORMAT", 0o400, len(expected) + 1)
        if not marker.startswith(MARKER):
            raise Refusal("UnsupportedFormat")
        if marker != expected:
            raise Refusal("IdentityMismatch")
        db, header = admission_file(files.root, "metadata.sqlite3", 0o400, 100)
        if (
            len(header) != 100
            or header[:16] != b"SQLite format 3\0"
            or int.from_bytes(header[60:64], "big") != 1
            or int.from_bytes(header[68:72], "big") != APPLICATION_ID
        ):
            raise Refusal("UnsupportedFormat")
        with closing(sql(root, "ro")) as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA foreign_keys=ON")
            if (
                schema_rows(conn) != expected_schema()
                or conn.execute("PRAGMA journal_mode").fetchone() != ("delete",)
                or conn.execute("PRAGMA integrity_check").fetchone() != ("ok",)
                or conn.execute("PRAGMA foreign_key_check").fetchone() is not None
            ):
                raise Refusal("InvalidStore")
            _check_history(conn)
            data = records(conn)
            if data["repository"] != [(1, repo, 1)]:
                raise Refusal("IdentityMismatch")
            for workspace, _, args, snapshot, version, parent, *_ in data["request"]:
                assert isinstance(workspace, bytes) and isinstance(snapshot, bytes)
                assert isinstance(version, int) and (
                    parent is None or isinstance(parent, int)
                )
                if args != request_digest(workspace, version, parent, snapshot):
                    raise Refusal("InvalidStore")
        statuses = []
        for _, _, snapshot in data["root"]:
            assert isinstance(snapshot, bytes)
            try:
                content.Verifier(files.read).snapshot(
                    SnapshotId(snapshot), max_file_bytes=0
                )
            except ContentError as error:
                if error.code == Code.UNAVAILABLE:
                    statuses.append("missing")
                else:
                    raise
            else:
                statuses.append("available")
        clean(files.root)
        files.check_binding()
        current = os.stat("metadata.sqlite3", dir_fd=files.root, follow_symlinks=False)
        if (current.st_dev, current.st_ino, current.st_size, current.st_ctime_ns) != (
            db.st_dev,
            db.st_ino,
            db.st_size,
            db.st_ctime_ns,
        ):
            raise Refusal("RecoveryRequired")
    return data, statuses


def sqlite_holder(root: Path, mode: str) -> None:
    if mode == "raw":
        with closing(sql(root, "rw")) as conn:
            hold(conn, True)
        return
    with (
        store_files(root) as files,
        files.locked("publication") if mode == "publication" else nullcontext(),
        files.locked("metadata-access"),
        closing(sql(root, "rw")) as conn,
    ):
        hold(conn, False)


def hold(conn: sqlite3.Connection, write: bool) -> None:
    conn.execute("SELECT id FROM workspace").fetchall()
    print("ready", flush=True)
    assert sys.stdin.readline() == "go\n"
    if write:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("PRAGMA user_version=19")
        conn.execute("COMMIT")


def process_case(root: Path, mode: str) -> None:
    with subprocess.Popen(
        [sys.executable, "-B", __file__, "--holder", str(root), mode],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as process:
        try:
            assert receive(process) == "ready"
            if mode == "raw":
                change_mode(root)
            else:
                with store_files(root) as files:
                    try:
                        with (
                            files.locked("publication", exclusive=True),
                            files.locked("metadata-access", exclusive=True),
                        ):
                            raise AssertionError(
                                "drain admitted an existing connection"
                            )
                    except StoreError as error:
                        assert error.code == "Busy"
                    assert stat.S_IMODE(metadata(root).stat().st_mode) == 0o600
            proceed(process)
            assert process.wait(timeout=10) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)


def run(parent: Path) -> dict[str, object]:
    held = parent / "held"
    seed_store(held, pending=True)
    db = metadata(held)
    original = digest(db)
    with closing(sql(held, "ro")) as conn:
        old_rows = records(conn)
    original_handle = PrivateStore.open(held, RepositoryId(REPO))
    try:
        process_case(held, "publication")
        process_case(held, "metadata")
        with (
            store_files(held) as files,
            files.locked("publication", exclusive=True),
            files.locked("metadata-access", exclusive=True),
        ):
            change_mode(held)
        try:
            original_handle.workspace(WorkspaceId(SPACE))
        except StoreError as error:
            assert error.code == "InvalidStore"
        else:
            raise AssertionError("old logical handle reopened the fence")
    finally:
        original_handle.close()
    data, availability = inspect_archive(held, REPO)
    assert data == old_rows
    assert data["request"][0][1] == b"pending" and data["request"][0][6] == "pending"
    assert availability == ["missing", "available", "available"]
    assert digest(db) == original
    rejected(lambda: inspect_archive(held, b"f" * 32), "IdentityMismatch")

    raw = parent / "raw"
    seed_store(raw, pending=False)
    db_path = metadata(raw)
    descriptor = os.open(db_path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        first = os.pread(descriptor, 1, 0)
        before = digest(db_path)
        process_case(raw, "raw")
        assert stat.S_IMODE(db_path.stat().st_mode) == 0o400
        assert os.pwrite(descriptor, first, 0) == 1
        os.fsync(descriptor)
        assert digest(db_path) != before
        with closing(sql(raw, "ro")) as conn:
            assert conn.execute("PRAGMA user_version").fetchone() == (19,)
    finally:
        os.close(descriptor)
    rejected(lambda: inspect_archive(raw, REPO), "UnsupportedFormat")

    fresh = parent / "fresh"
    initialize(fresh)
    try:
        with PrivateStore.open(fresh, RepositoryId(REPO)):
            raise AssertionError("v1 writer admitted v2")
    except StoreError as error:
        assert error.code == "InvalidStore"
    with closing(connection(held, "ro")) as conn:
        rejected(lambda: admit(held, conn), "UnsupportedFormat")

    hot = parent / "hot"
    seed_store(hot, pending=False)
    crash_sql(
        metadata(hot),
        "CREATE TABLE after_crash(v BLOB) STRICT\n"
        "INSERT INTO after_crash VALUES(zeroblob(4194304))",
        False,
    )
    change_mode(hot)
    side = hot / SIDE_FILES[0]
    with side.open("rb") as stream:
        assert stream.read(8) == bytes.fromhex("d9d505f920a163d7")
    witness = digest(side), digest(metadata(hot))
    rejected(lambda: inspect_archive(hot, REPO), "RecoveryRequired")
    assert witness == (digest(side), digest(metadata(hot)))
    return {
        "fresh_version_cross_refusals": 2,
        "cooperative_process_drain_cases": 2,
        "old_handle_fence": True,
        "raw_sql_committed_after_chmod": True,
        "open_fd_pwrite_after_chmod": True,
        "archive_saved": 2,
        "archive_pending": 1,
        "archive_hot_refused_unchanged": True,
    }


def main() -> None:
    if len(sys.argv) == 4 and sys.argv[1] == "--holder":
        sqlite_holder(guard_root(Path(sys.argv[2])), sys.argv[3])
        return
    directory = guard_root(Path(sys.argv[1]))
    with TemporaryDirectory(prefix="m23a1-archive-", dir=directory) as folder:
        print(json.dumps(run(Path(folder))))


if __name__ == "__main__":
    main()
