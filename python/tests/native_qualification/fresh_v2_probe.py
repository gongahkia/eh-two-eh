"""Fresh detached-v2 contract witness. Only creates stores under disposable roots."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from native_probe import guard_root, proceed, receive
from operation_vectors import KEY, REPO, SPACE, vectors, wire
from yeokcham import codec, content
from yeokcham.codec import Value
from yeokcham.errors import ContentError
from yeokcham.identities import SnapshotId, StoredObjectId
from yeokcham.object_files import ObjectFiles, check_runtime
from yeokcham.private_schema import APPLICATION_ID, schema_rows

SCHEMA = Path(__file__).with_name("fresh_v2_reference.sql")
FORMAT = b"YEOKCHAM-PY-PRIVATE\n2\n" + REPO.hex().encode() + b"\n"
OTHER = b"b" * 16
DOMAIN = b"yeokcham/restore-draft/v1\0"
MAX_SEQUENCE = 2**63 - 2
SIDECARS = ("metadata.sqlite3-journal", "metadata.sqlite3-wal", "metadata.sqlite3-shm")


class Refusal(Exception):
    """Expected refusal from the reference admission."""


def connection(path: Path, mode: str) -> sqlite3.Connection:
    conn = sqlite3.connect(
        (path / "metadata.sqlite3").as_uri() + f"?mode={mode}&vfs=unix",
        uri=True,
        autocommit=True,
    )
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA recursive_triggers=ON")
    if mode == "ro":
        conn.execute("PRAGMA query_only=ON")
    else:
        conn.execute("PRAGMA synchronous=EXTRA")
    return conn


def schema(conn: sqlite3.Connection) -> None:
    statement = ""
    for line in SCHEMA.read_text().splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            conn.execute(statement)
            statement = ""
    assert not statement.strip()


def schema_signature() -> list[tuple[str, str, str, str]]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as conn:
        schema(conn)
        return schema_rows(conn)


def flush_dir(path: Path) -> None:
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def initialize(path: Path) -> None:
    check_runtime(path)
    path.mkdir(mode=0o700)
    for name in ("objects", "locks"):
        (path / name).mkdir(mode=0o700)
    for name in ("publication", "metadata-access"):
        fd = os.open(path / "locks" / name, os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    with closing(connection(path, "rwc")) as conn:
        db = path / "metadata.sqlite3"
        db.chmod(0o600)
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
        conn.execute("BEGIN IMMEDIATE")
        schema(conn)
        conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
        conn.execute("PRAGMA user_version=2")
        conn.execute("INSERT INTO repository VALUES(1,?,'detached-v1')", (REPO,))
        for space in (SPACE, OTHER):
            conn.execute("INSERT INTO space(id) VALUES(?)", (space,))
        conn.execute("COMMIT")
    with db.open("rb") as stream:
        os.fsync(stream.fileno())
    for directory in (path / "objects", path / "locks", path, path.parent):
        flush_dir(directory)
    fd = os.open(path / "FORMAT", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o400)
    try:
        assert os.write(fd, FORMAT) == len(FORMAT)
        os.fsync(fd)
    finally:
        os.close(fd)
    flush_dir(path)
    flush_dir(path.parent)


@contextmanager
def store_files(path: Path) -> Iterator[ObjectFiles]:
    check_runtime(path)
    files = ObjectFiles(path, lambda _: None, 0.5)
    try:
        yield files
    finally:
        files.close()


def u64(value: Value, maximum: int = 2**63 - 1) -> int:
    if type(value) is not int or not 0 <= value <= maximum:
        raise Refusal("InvalidContent")
    return value


def draft_decoded(raw: bytes) -> tuple[object, ...]:
    row = codec.decode(raw, max_bytes=192, max_depth=2, max_items=14)
    if not isinstance(row, list) or len(row) != 10:
        raise Refusal("InvalidEncoding")
    (
        tag,
        version,
        repo,
        space,
        expected,
        source,
        nxt,
        source_state,
        target,
        target_state,
    ) = row
    if type(tag) is not int or type(version) is not int:
        raise Refusal("InvalidEncoding")
    if (tag, version) != (9, 1):
        raise Refusal("UnsupportedFormat")
    for value, width in (
        (repo, 32),
        (space, 16),
        (source_state, 32),
        (target_state, 32),
    ):
        if not isinstance(value, bytes) or len(value) != width:
            raise Refusal("InvalidContent")
    for value in (source, target):
        u64(value, MAX_SEQUENCE)
    if nxt is not None:
        u64(nxt, MAX_SEQUENCE)
    u64(expected)
    if repo != REPO:
        raise Refusal("IdentityMismatch")
    if wire(row) != raw:
        raise Refusal("InvalidEncoding")
    identity = hashlib.sha256(DOMAIN + raw).digest()
    return identity, space, expected, source, nxt, source_state, target, target_state


def admit(path: Path, conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA application_id").fetchone() != (APPLICATION_ID,):
        raise Refusal("UnsupportedFormat")
    if conn.execute("PRAGMA user_version").fetchone() != (2,):
        raise Refusal("UnsupportedFormat")
    if schema_rows(conn) != schema_signature():
        raise Refusal("InvalidStore")
    if conn.execute("SELECT singleton,id,profile FROM repository").fetchall() != [
        (1, REPO, "detached-v1")
    ]:
        raise Refusal("IdentityMismatch")
    if conn.execute("PRAGMA journal_mode").fetchone() != ("delete",):
        raise Refusal("InvalidStore")
    if (
        conn.execute("PRAGMA integrity_check").fetchone() != ("ok",)
        or conn.execute("PRAGMA foreign_key_check").fetchone() is not None
    ):
        raise Refusal("InvalidStore")
    if (path / "FORMAT").read_bytes() != FORMAT:
        raise Refusal("UnsupportedFormat")
    for *columns, raw in conn.execute(
        "SELECT id,space,expected_version,source_seq,expected_next,source_state,"
        "target_seq,target_state,wire FROM restore_draft"
    ):
        if tuple(columns) != draft_decoded(raw):
            raise Refusal("InvalidStore")
    for workspace, digest, version, parent, snapshot in conn.execute(
        "SELECT space,digest,expected_version,parent,snapshot FROM save_request"
    ):
        if digest != request_digest(workspace, version, parent, snapshot):
            raise Refusal("InvalidStore")


def inspect_clean(path: Path) -> tuple[int, int]:
    with (
        store_files(path) as files,
        files.locked("publication", read_only=True),
        files.locked("metadata-access", exclusive=True, read_only=True),
    ):
        if any(os.path.lexists(path / name) for name in SIDECARS):
            raise Refusal("RecoveryRequired")
        with closing(connection(path, "ro")) as conn:
            admit(path, conn)
            roots = [
                SnapshotId(raw) for (raw,) in conn.execute("SELECT snapshot FROM save")
            ]
            drafts = conn.execute("SELECT count(*) FROM restore_draft").fetchone()[0]
        for root in roots:
            content.Verifier(files.read).snapshot(root, max_file_bytes=0)
        files.check_binding()
        return len(roots), int(drafts)


def request_digest(
    space: bytes, version: int, parent: int | None, state: bytes
) -> bytes:
    return hashlib.sha256(
        b"yeokcham/private-request/m1b1\0" + wire([1, space, version, parent, state])
    ).digest()


def draft(
    conn: sqlite3.Connection, raw: bytes, key: bytes, files: ObjectFiles
) -> bytes:
    oid, space, version, source, nxt, source_state, target, target_state = (
        draft_decoded(raw)
    )
    assert isinstance(oid, bytes) and isinstance(space, bytes)
    prior = conn.execute(
        "SELECT id,wire FROM restore_draft WHERE space=? AND key=?", (space, key)
    ).fetchone()
    if prior is not None:
        if prior != (oid, raw):
            raise Refusal("RequestMismatch")
        return oid
    if cursor(conn, space) != (version, source, nxt):
        raise Refusal("Stale")
    for seq, state in ((source, source_state), (target, target_state)):
        if conn.execute(
            "SELECT snapshot FROM save WHERE space=? AND seq=?", (space, seq)
        ).fetchone() != (state,):
            raise Refusal("IdentityMismatch")
        assert isinstance(state, bytes)
        content.Verifier(files.read).snapshot(SnapshotId(state), max_file_bytes=0)
    conn.execute(
        "INSERT INTO restore_draft VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            oid,
            space,
            key,
            version,
            source,
            nxt,
            source_state,
            target,
            target_state,
            raw,
        ),
    )
    return oid


def stage(files: ObjectFiles, body: bytes) -> bytes:
    def put(identity: StoredObjectId, raw: bytes) -> None:
        files.put(identity, len(raw), [raw])

    cid = content.write_content([body], put)
    raw = content.encode_tree([content.File(b"f", content.Mode.REGULAR, cid)])
    tree = codec.object_id(raw)
    put(tree, raw)
    raw = content.encode_snapshot(content.TreeId(tree.raw))
    root = codec.object_id(raw)
    put(root, raw)
    return root.raw


def cursor(
    conn: sqlite3.Connection, space: bytes
) -> tuple[int, int | None, int | None]:
    result = conn.execute(
        "SELECT version,cursor,next_seq FROM space WHERE id=?", (space,)
    ).fetchone()
    assert result is not None
    return result


def record(
    conn: sqlite3.Connection,
    space: bytes,
    key: bytes,
    expected: tuple[int, int | None, int | None],
    state: bytes,
) -> tuple[int, int, int]:
    version, parent, seq = expected
    digest = request_digest(space, version, parent, state)
    row = conn.execute(
        "SELECT digest,changed,result_seq,result_version FROM save_request WHERE space=? AND key=?",
        (space, key),
    ).fetchone()
    if row is not None:
        if row[0] != digest:
            raise Refusal("RequestMismatch")
        return row[1:]
    if cursor(conn, space) != expected:
        raise Refusal("Stale")
    previous = conn.execute(
        "SELECT snapshot FROM save WHERE space=? AND seq=?", (space, parent)
    ).fetchone()
    changed = int(previous != (state,))
    result_seq = seq if changed else parent
    if result_seq is None or version + changed >= 2**63:
        raise Refusal("ResourceLimit")
    result = changed, result_seq, version + changed
    conn.execute(
        "INSERT INTO save_request VALUES(?,?,?,?,?,?,?,?,?)",
        (space, key, digest, version, parent, state, *result),
    )
    if changed:
        conn.execute(
            "INSERT INTO save VALUES(?,?,?,?,?)",
            (space, result_seq, parent, state, key),
        )
    return result


def child(path: Path, space: bytes, case: str) -> None:
    with (
        store_files(path) as files,
        files.locked("workspace-" + space.hex(), exclusive=True),
        files.locked("publication"),
        files.locked("metadata-access"),
        closing(connection(path, "rw")) as conn,
    ):
        admit(path, conn)
        input_state = stage(files, b"process content-" + space)
        content.Verifier(files.read).snapshot(SnapshotId(input_state), max_file_bytes=0)
        expected = cursor(conn, space)
        print("ready", flush=True)
        assert sys.stdin.readline() == "go\n"
        conn.execute("BEGIN IMMEDIATE")
        record(conn, space, case.encode(), expected, input_state)
        if case != "precommit":
            conn.execute("COMMIT")
        os._exit(71)


@contextmanager
def spawn(path: Path, space: bytes, case: str) -> Iterator[subprocess.Popen[bytes]]:
    with subprocess.Popen(
        [sys.executable, "-B", __file__, "--child", str(path), space.hex(), case],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as process:
        try:
            assert receive(process) == "ready"
            yield process
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)


def rejected(call: Callable[[], object], expected: str) -> None:
    try:
        call()
    except Refusal as error:
        assert str(error) == expected, error
    except (ContentError, sqlite3.IntegrityError, sqlite3.OperationalError):
        assert expected == "invalid", expected
    else:
        raise AssertionError("missing refusal: " + expected)


def draft_vector() -> None:
    raw = bytes.fromhex(
        "8a09015820"
        + "72" * 32
        + "50"
        + "77" * 16
        + "0201025820"
        + "79" * 32
        + "005820"
        + "78" * 32
    )
    value = [9, 1, REPO, SPACE, 2, 1, 2, b"y" * 32, 0, b"x" * 32]
    assert raw == wire(value) == codec.encode(value)
    assert draft_decoded(raw)[0] == bytes.fromhex(
        "c90d9b46653934d624bc26b12bd62cb7937c35338fd00128d1df49abb5f535ed"
    )
    rejected(lambda: draft_decoded(raw + b"\0"), "invalid")
    wrong = list(value)
    wrong[2] = bytes(32)
    rejected(lambda: draft_decoded(wire(wrong)), "IdentityMismatch")
    wrong = list(value)
    wrong[7] = b"bad"
    rejected(lambda: draft_decoded(wire(wrong)), "InvalidContent")
    rejected(lambda: draft_decoded(wire(vectors()[0])), "invalid")


def run(root: Path) -> dict[str, int]:
    draft_vector()
    path = root / "fresh"
    initialize(path)
    with (
        spawn(path, SPACE, "precommit") as a,
        spawn(path, OTHER, "lost-response") as b,
    ):
        proceed(b)
        assert b.wait(timeout=10) == 71
        with closing(connection(path, "ro")) as inspect:
            assert cursor(inspect, SPACE) == (0, None, 0)
            assert cursor(inspect, OTHER) == (1, 0, 1)
        proceed(a)
        assert a.wait(timeout=10) == 71

    with store_files(path) as files, closing(connection(path, "rw")) as conn:
        admit(path, conn)
        assert cursor(conn, SPACE) == (0, None, 0)
        assert cursor(conn, OTHER) == (1, 0, 1)
        recovered = conn.execute(
            "SELECT snapshot FROM save WHERE space=?", (OTHER,)
        ).fetchone()[0]
        assert record(conn, OTHER, b"lost-response", (0, None, 0), recovered) == (
            1,
            0,
            1,
        )
        rejected(
            lambda: record(conn, OTHER, b"lost-response", (0, None, 0), b"x" * 32),
            "RequestMismatch",
        )
        first = stage(files, b"first")
        later = stage(files, b"later")
        for key, state in ((b"first", first), (b"later", later), (b"unchanged", later)):
            content.Verifier(files.read).snapshot(SnapshotId(state), max_file_bytes=0)
            conn.execute("BEGIN IMMEDIATE")
            record(conn, SPACE, key, cursor(conn, SPACE), state)
            conn.execute("COMMIT")
        assert cursor(conn, SPACE) == (2, 1, 2)
        raw = wire([9, 1, REPO, SPACE, 2, 1, 2, later, 0, first])
        d = draft_decoded(raw)
        assert draft(conn, raw, KEY, files) == d[0]
        same_key_new_body = wire([9, 1, REPO, SPACE, 2, 1, 2, later, 1, later])
        rejected(lambda: draft(conn, same_key_new_body, KEY, files), "RequestMismatch")
        admit(path, conn)
        wrong = list(d)
        # use a real State from the other Space at sequence zero
        wrong[7] = recovered
        negatives: tuple[tuple[str, tuple[object, ...]], ...] = (
            ("DELETE FROM save", ()),
            ("UPDATE save_request SET digest=zeroblob(32)", ()),
            ("UPDATE space SET cursor=0 WHERE id=?", (SPACE,)),
            ("INSERT OR REPLACE INTO repository VALUES(1,?,'detached-v1')", (REPO,)),
            (
                "INSERT INTO restore_draft VALUES(?,?,?, ?,?,?,?,?,?,?)",
                (b"d" * 32, SPACE, b"other-key", *wrong[2:], raw),
            ),
            (
                "INSERT INTO restore_draft VALUES(?,?,?, ?,?,?,?,?,?,?)",
                (b"d" * 32, SPACE, KEY, *d[2:], raw),
            ),
            ("INSERT INTO draft_close VALUES(zeroblob(32))", ()),
            (
                "CREATE TEMP TRIGGER phase_skip AFTER INSERT ON operation BEGIN SELECT 1; END",
                (),
            ),
        )
        for sql, args in negatives:
            rejected(lambda sql=sql, args=args: conn.execute(sql, args), "invalid")
        conn.execute("BEGIN IMMEDIATE")
        expected = cursor(conn, SPACE)
        orphan = (
            SPACE,
            b"orphan",
            request_digest(SPACE, 2, 1, first),
            *expected[:2],
            first,
            1,
            2,
            3,
        )
        conn.execute("INSERT INTO save_request VALUES(?,?,?,?,?,?,?,?,?)", orphan)
        duplicate = (SPACE, b"duplicate", *orphan[2:])
        rejected(
            lambda: conn.execute(
                "INSERT INTO save_request VALUES(?,?,?,?,?,?,?,?,?)", duplicate
            ),
            "invalid",
        )
        rejected(lambda: conn.execute("COMMIT"), "invalid")
        conn.execute("ROLLBACK")
        assert (
            conn.execute(
                "SELECT 1 FROM save_request WHERE key=x'6f727068616e'"
            ).fetchone()
            is None
        )
        conn.execute("INSERT INTO draft_close VALUES(?)", (d[0],))
        rejected(lambda: conn.execute("DELETE FROM draft_close"), "invalid")
        assert cursor(conn, SPACE) == (2, 1, 2)
        conn.execute("BEGIN IMMEDIATE")
        record(conn, SPACE, b"after-draft", (2, 1, 2), first)
        conn.execute("COMMIT")
        assert cursor(conn, SPACE) == (3, 2, 3)
        assert draft(conn, raw, KEY, files) == d[0]
        rejected(lambda: draft(conn, raw, b"new-key", files), "Stale")
        assert inspect_clean(path) == (4, 1)
        conn.execute("PRAGMA user_version=1")
        rejected(lambda: admit(path, conn), "UnsupportedFormat")
        conn.execute("PRAGMA user_version=2")
        conn.execute("CREATE TABLE unknown(a INTEGER) STRICT")
        rejected(lambda: admit(path, conn), "InvalidStore")
        conn.execute("DROP TABLE unknown")
        (path / SIDECARS[2]).write_bytes(b"unexpected sidecar")
        rejected(lambda: inspect_clean(path), "RecoveryRequired")
        assert (path / SIDECARS[2]).read_bytes() == b"unexpected sidecar"
    return {
        "sql_negatives": len(negatives) + 5,
        "independent_processes": 2,
        "forced_process_exits": 2,
        "retained_saves": 4,
        "closed_drafts": 1,
        "stale_draft_original_key_replays": True,
        "read_only_sidecar_refusal": True,
    }


def main() -> None:
    if len(sys.argv) == 5 and sys.argv[1] == "--child":
        child(guard_root(Path(sys.argv[2])), bytes.fromhex(sys.argv[3]), sys.argv[4])
        return
    directory = guard_root(Path(sys.argv[1]))
    with TemporaryDirectory(prefix="m23a1-fresh-", dir=directory) as folder:
        print(json.dumps(run(Path(folder))))


if __name__ == "__main__":
    main()
