"""Reference SQL and migration fault witnesses. All stores are disposable."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from native_probe import guard_root
from operation_vectors import (
    KEY,
    OPERATION,
    REPO,
    SPACE,
    TARGET,
    identity,
    vectors,
    wire,
)
from yeokcham import codec, content
from yeokcham.errors import Code, ContentError
from yeokcham.identities import RepositoryId, SnapshotId, WorkspaceId
from yeokcham.private_store import PrivateStore, StoreError

SCHEMA = Path(__file__).with_name("operation_schema.sql")
CHECKS: list[str] = []
B = b"b" * 16


def counted(name: str) -> None:
    CHECKS.append(name)


def open_sql(path: Path, mode: str = "rw") -> sqlite3.Connection:
    db = sqlite3.connect(
        f"{path.as_uri()}?mode={mode}&vfs=unix", uri=True, autocommit=True
    )
    db.execute("PRAGMA foreign_keys=ON")
    if mode != "ro":
        db.execute("PRAGMA synchronous=EXTRA")
    return db


def reject(run: Callable[[], object], label: str) -> None:
    try:
        run()
    except sqlite3.IntegrityError:
        counted(label)
    else:
        raise AssertionError(label)


def inspect(db: sqlite3.Connection) -> None:
    assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert not db.execute("PRAGMA foreign_key_check").fetchall()


def create_plan(db: sqlite3.Connection, space: bytes, op: bytes) -> bytes:
    if not db.execute("SELECT 1 FROM workspace WHERE space=?", (space,)).fetchone():
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO workspace VALUES(?,2,1,2)", (space,))
        db.execute("INSERT INTO capture VALUES(?,0,?,NULL)", (space, TARGET))
        db.execute("INSERT INTO capture VALUES(?,1,?,0)", (space, b"q" * 32))
        db.execute("COMMIT")
    example = vectors()[0]
    example[3:10] = [space, 0, op, [space, 0], TARGET, [2, 1, 2], b"a" * 16]
    example[19] = [[1, 1, op, *vectors()[1][3:]]]
    plan = identity(example)
    db.execute(
        "INSERT INTO plan VALUES(?,?,?,?,2,1,0,?,1,?)",
        (plan, REPO, space, op, TARGET, wire(example)),
    )
    return plan


def start(
    db: sqlite3.Connection, op: bytes, space: bytes, plan: bytes, key: bytes = KEY
) -> None:
    db.execute(
        "INSERT INTO operation VALUES(?,?,?,?,?,0,0,0,NULL)",
        (op, space, plan, key, identity([7, 1, REPO, space, 0, op, plan])),
    )


class RequestMismatch(ValueError):
    pass


def historical_result(
    db: sqlite3.Connection, space: bytes, key: bytes, arguments: bytes
) -> tuple[int, int]:
    row = db.execute(
        "SELECT r.sequence,r.version,o.args FROM result r JOIN operation o "
        "ON r.op=o.id WHERE o.space=? AND o.key=?",
        (space, key),
    ).fetchone()
    assert row is not None
    sequence, version, digest = row
    if digest != arguments:
        raise RequestMismatch(key)
    return int(sequence), int(version)


def set_phase(
    db: sqlite3.Connection,
    op: bytes,
    phase: int,
    serial: int,
    origin: int | None = None,
) -> int:
    return db.execute(
        "UPDATE operation SET phase=?,serial=serial+1,origin=? WHERE id=? AND serial=?",
        (phase, origin, op, serial),
    ).rowcount


def crash_sql(path: Path, statement: str, commit: bool) -> None:
    program = """
import os, sqlite3, sys
c=sqlite3.connect(sys.argv[1], autocommit=True)
c.execute('PRAGMA foreign_keys=ON')
c.execute('PRAGMA synchronous=EXTRA')
c.execute('PRAGMA cache_size=2')
c.execute('BEGIN IMMEDIATE')
for statement in sys.argv[2].splitlines():
    c.execute(statement)
if sys.argv[3]=='1': c.execute('COMMIT')
os._exit(77)
"""
    process = subprocess.run(
        [sys.executable, "-B", "-c", program, str(path), statement, str(int(commit))],
        check=False,
        timeout=15,
    )
    assert process.returncode == 77


def modeled(path: Path) -> None:
    with closing(open_sql(path, "rwc")) as db:
        db.executescript(SCHEMA.read_text())
        # The reference triggers close immutability across independently
        # appended facts. SQL is not a proof of the bytes inside a BLOB.
        for table in (
            "capture",
            "plan",
            "reservation",
            "pair",
            "materialized",
            "recovery",
            "result",
        ):
            for verb in ("UPDATE", "DELETE"):
                db.execute(
                    f"CREATE TRIGGER no_{table}_{verb} BEFORE {verb} ON {table} "
                    "BEGIN SELECT RAISE(ABORT,'immutable fact'); END"
                )
        plan = create_plan(db, SPACE, OPERATION)
        start(db, OPERATION, SPACE, plan)
        reject(lambda: start(db, b"X" * 16, SPACE, plan), "duplicate plan/operation")
        competitor = create_plan(db, SPACE, b"c" * 16)
        reject(
            lambda: start(db, b"c" * 16, SPACE, competitor, b"other"),
            "one active operation",
        )
        reject(lambda: db.execute("UPDATE plan SET wire=x'01'"), "immutable plan")
        other = create_plan(db, B, b"d" * 16)
        start(db, b"d" * 16, B, other)
        counted("two active independent Spaces")
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO reservation VALUES(?,2,?,0)", (B, b"d" * 16))
        db.execute("UPDATE workspace SET next_seq=3 WHERE space=? AND next_seq=2", (B,))
        db.execute("COMMIT")
        counted("Prepare reservation")
        assert set_phase(db, b"d" * 16, 7, 0) == 1
        db.execute("UPDATE workspace SET next_seq=NULL WHERE space=?", (B,))
        next_plan = create_plan(db, B, b"n" * 16)
        start(db, b"n" * 16, B, next_plan, b"next")
        reject(
            lambda: db.execute(
                "INSERT INTO reservation VALUES(?,2,?,0)", (B, b"n" * 16)
            ),
            "burned cancelled gap",
        )
        reject(
            lambda: db.execute(
                "INSERT INTO reservation VALUES(?,3,?,0)", (B, b"n" * 16)
            ),
            "allocator exhaustion",
        )
        assert set_phase(db, OPERATION, 1, 0) == 1
        reject(
            lambda: set_phase(db, OPERATION, 2, 1), "attempt count cannot Materialize"
        )
        reject(
            lambda: db.execute(
                "INSERT INTO materialized VALUES(?,0,2,?)", (OPERATION, b"m" * 32)
            ),
            "missing independent pair coverage",
        )
        assert set_phase(db, OPERATION, 5, 1, 1) == 1
        assert db.execute(
            "SELECT plan FROM operation WHERE id=?", (OPERATION,)
        ).fetchone() == (plan,)
        counted("Paused retains intent")
        assert set_phase(db, OPERATION, 1, 2) == 1
        assert set_phase(db, OPERATION, 1, 2) == 0
        counted("retry cannot repeat serial")
        db.executemany(
            "INSERT INTO pin VALUES(?,0,?,?)",
            [(OPERATION, 0, TARGET), (OPERATION, 1, b"s" * 32)],
        )
        reject(
            lambda: db.execute("DELETE FROM pin WHERE op=?", (OPERATION,)),
            "unowned release refused",
        )
        reject(
            lambda: db.execute("UPDATE pin SET state=zeroblob(32)"),
            "immutable pins cannot be retargeted",
        )
        reject(
            lambda: db.execute("DELETE FROM operation WHERE id=?", (OPERATION,)),
            "operation tombstone retained",
        )
        assert set_phase(db, b"n" * 16, 1, 0) == 1
        assert set_phase(db, b"n" * 16, 5, 1, 1) == 1
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO recovery VALUES(?,1,?)", (b"n" * 16, b"i" * 32))
        db.execute(
            "UPDATE operation SET phase=6,generation=1,origin=NULL,serial=3 WHERE id=? AND serial=2",
            (b"n" * 16,),
        )
        db.execute("COMMIT")
        assert db.execute(
            "SELECT plan,generation,phase FROM operation WHERE id=?", (b"n" * 16,)
        ).fetchone() == (next_plan, 1, 6)
        reject(
            lambda: db.execute(
                "INSERT INTO pair VALUES(?,0,0,4,?)", (b"n" * 16, b"p" * 32)
            ),
            "stale recovery generation",
        )
        counted("recovery under same operation owner")
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO pair VALUES(?,0,0,4,?)", (OPERATION, b"p" * 32))
        assert set_phase(db, OPERATION, 1, 3) == 1
        db.execute("COMMIT")
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO materialized VALUES(?,0,5,?)", (OPERATION, b"m" * 32))
        assert set_phase(db, OPERATION, 2, 4) == 1
        db.execute("COMMIT")
        reject(
            lambda: set_phase(db, OPERATION, 1, 5), "no file replay after Materialized"
        )
        inspect(db)
    xb = OPERATION.hex()
    statement = f"""INSERT INTO result VALUES(x'{xb}',x'{SPACE.hex()}',0,3)
UPDATE workspace SET cursor=0,version=3 WHERE space=x'{SPACE.hex()}' AND version=2
UPDATE operation SET phase=3,serial=6 WHERE id=x'{xb}' AND serial=5"""
    crash_sql(path, statement, False)
    with closing(open_sql(path)) as db:
        assert db.execute(
            "SELECT phase,serial FROM operation WHERE id=?", (OPERATION,)
        ).fetchone() == (2, 5)
        assert not db.execute("SELECT 1 FROM result").fetchall()
        counted("interrupted before COMMIT")
    crash_sql(path, statement, True)
    with closing(open_sql(path)) as db:
        assert historical_result(
            db, SPACE, KEY, identity([7, 1, REPO, SPACE, 0, OPERATION, plan])
        ) == (0, 3)
        counted("lost acknowledged COMMIT and original key replay")
        try:
            historical_result(
                db, SPACE, KEY, identity([7, 1, REPO, SPACE, 0, b"c" * 16, competitor])
            )
        except RequestMismatch:
            counted("original key rejects changed arguments")
        else:
            raise AssertionError("original key accepted changed arguments")
        reject(lambda: set_phase(db, OPERATION, 4, 6), "completion without retention")
    transfer = f"""INSERT INTO pin SELECT op,1,role,state FROM pin WHERE op=x'{xb}' AND owner=0
UPDATE operation SET phase=4,serial=7 WHERE id=x'{xb}' AND serial=6
DELETE FROM pin WHERE op=x'{xb}' AND owner=0"""
    crash_sql(path, transfer, False)
    with closing(open_sql(path)) as db:
        assert db.execute("SELECT DISTINCT owner FROM pin").fetchall() == [(0,)]
        assert db.execute(
            "SELECT phase,serial FROM operation WHERE id=?", (OPERATION,)
        ).fetchone() == (3, 6)
    crash_sql(path, transfer, True)
    with closing(open_sql(path)) as db:
        assert db.execute("SELECT DISTINCT owner FROM pin").fetchall() == [(1,)]
        assert db.execute(
            "SELECT cursor,next_seq,version FROM workspace WHERE space=?", (SPACE,)
        ).fetchone() == (0, 2, 3)
        db.execute("INSERT INTO capture VALUES(?,2,?,0)", (SPACE, b"b" * 32))
        assert db.execute(
            "SELECT sequence,parent FROM capture WHERE space=? ORDER BY sequence",
            (SPACE,),
        ).fetchall() == [(0, None), (1, 0), (2, 0)]
        inspect(db)
    counted("atomic interrupted and committed pin handoff")
    counted("branch parents to selected earlier Save")


def records(c: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    return {
        name: c.execute(f"SELECT * FROM {name} ORDER BY 1,2").fetchall()
        for name in ("repository", "workspace", "capture", "request", "root")
    }


def seed_store(path: Path, *, pending: bool) -> None:
    with PrivateStore.initialize(path, RepositoryId(REPO)) as store:
        workspace = WorkspaceId(SPACE)
        store.register_workspace(workspace)
        for index, body in enumerate((b"original\n", b"later\n")):
            raw_objects = {}
            cid = content.write_content([body], raw_objects.__setitem__)
            raw_tree = content.encode_tree(
                [content.File(b"fixture", content.Mode.REGULAR, cid)]
            )
            oid = codec.object_id(raw_tree)
            raw_objects[oid] = raw_tree
            raw_state = content.encode_snapshot(content.TreeId(oid.raw))
            state = codec.object_id(raw_state)
            raw_objects[state] = raw_state
            store.append_capture(
                workspace,
                SnapshotId(state.raw),
                raw_objects.get,
                expected=store.workspace(workspace),
                key=f"v1-{index}".encode(),
            )
        if pending:
            try:
                store.append_capture(
                    workspace,
                    SnapshotId(b"?" * 32),
                    lambda _: None,
                    expected=store.workspace(workspace),
                    key=b"pending",
                )
            except ContentError as error:
                assert error.code == Code.UNAVAILABLE
            else:
                raise AssertionError("missing closure was captured")
        report = store.verify_roots()
        assert report.completed == 2 and report.incomplete_pending == int(pending)


def read_only_version(dbpath: Path, expected: int) -> None:
    with closing(open_sql(dbpath, "ro")) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (expected,)
        inspect(db)


def migration(root: Path) -> None:
    source = root / "v1"
    seed_store(source, pending=True)
    with PrivateStore.open(source, RepositoryId(REPO)) as old:
        assert old.verify_roots().incomplete_pending == 1
    path = source / "metadata.sqlite3"
    with closing(open_sql(path)) as old:
        before = records(old)
        pending = [row for row in before["request"] if row[1] == b"pending"]
        assert len(pending) == 1 and pending[0][6] == "pending"
        assert (SPACE, b"pending", b"?" * 32) in before["root"]
    crash_sql(
        path,
        "CREATE TABLE scratch_upgrade(v BLOB) STRICT\n"
        "INSERT INTO scratch_upgrade VALUES(zeroblob(4194304))\n"
        "PRAGMA user_version=2",
        False,
    )
    journal = source / "metadata.sqlite3-journal"
    with journal.open("rb") as stream:
        assert stream.read(8) == bytes.fromhex("d9d505f920a163d7")
    with PrivateStore.open(source, RepositoryId(REPO)):
        pass
    assert not journal.exists()
    with closing(open_sql(path)) as old:
        assert records(old) == before
    counted("scratch v1 transactional interruption preserves original rows")
    target_path = root / "candidate.sqlite"
    with (
        closing(open_sql(path, "ro")) as old,
        closing(open_sql(target_path, "rwc")) as newer,
    ):
        old.backup(newer)
        assert records(newer) == before
        newer.execute("BEGIN IMMEDIATE")
        newer.execute("PRAGMA user_version=2")
        newer.execute(
            "CREATE TABLE migration_gate(active INTEGER CHECK(active IN (0,1))) STRICT"
        )
        newer.execute("INSERT INTO migration_gate VALUES(0)")
        newer.execute("COMMIT")
        assert records(newer) == before
        assert (
            newer.execute(
                "UPDATE migration_gate SET active=1 WHERE active=0 AND NOT EXISTS"
                "(SELECT 1 FROM request WHERE state='pending')"
            ).rowcount
            == 0
        )
        assert newer.execute("SELECT active FROM migration_gate").fetchone() == (0,)
        counted("incomplete v1 pending blocks promotion, remains recoverable")
    read_only_version(target_path, 2)
    counted("verified logical rows survive copy with distinct inert v2 version")
    assert path.stat().st_mode & 0o777 == 0o600
    # Independent actual-v1 reader refusal using a distinct disposable copy.
    altered = root / "copy-v2"
    seed_store(altered, pending=False)
    changed = altered / "metadata.sqlite3"
    with closing(open_sql(changed)) as db:
        db.execute("PRAGMA user_version=2")
    before_bytes = changed.read_bytes()
    try:
        PrivateStore.open(altered, RepositoryId(REPO))
    except StoreError as error:
        assert error.code == "InvalidStore"
    else:
        raise AssertionError("v1 accepted v2")
    assert changed.read_bytes() == before_bytes
    counted("v1 version refusal without mutation")

    # Proposed source-retirement fence, qualified in isolation. New-reader
    # activation and native identity continuity are deliberately separate.
    old_handle = PrivateStore.open(source, RepositoryId(REPO))
    try:
        before_bytes = path.read_bytes()
        expected = old_handle.workspace(WorkspaceId(SPACE))
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fchmod(fd, 0o400)
            os.fsync(fd)
        finally:
            os.close(fd)
        parent = os.open(source, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        try:
            old_handle.append_capture(
                WorkspaceId(SPACE),
                SnapshotId(b"?" * 32),
                lambda _: None,
                expected=expected,
                key=b"must-refuse",
            )
        except StoreError as error:
            assert error.code == "InvalidStore"
        else:
            raise AssertionError("existing v1 handle wrote after fence")
        assert (
            hashlib.sha256(path.read_bytes()).digest()
            == hashlib.sha256(before_bytes).digest()
        )
        read_only_version(path, 1)
        counted("v1 live handle refuses 0400 fence and raw v1 inspection remains")
    finally:
        old_handle.close()


def handoff_trial(root: Path, *, stale_source: bool = False) -> None:
    """Process windows around a caller-owned disposable v1 and inert copies."""
    source = root / "handoff-v1"
    seed_store(source, pending=False)
    original = source / "metadata.sqlite3"
    archive_hash = hashlib.sha256(original.read_bytes()).digest()
    locator = source / "HANDOFF"
    target, competitor = root / "handoff-a.sqlite", root / "handoff-b.sqlite"
    control = vectors()[8]
    control[3] = archive_hash
    receipt = wire(control)
    other_control = list(control)
    other_control[6] = b"i" * 16
    with closing(open_sql(original, "ro")) as db:
        initial = records(db)
        for dest, binding in ((target, receipt), (competitor, wire(other_control))):
            with closing(open_sql(dest, "rwc")) as candidate:
                db.backup(candidate)
                candidate.execute("PRAGMA user_version=2")
                candidate.execute(
                    "CREATE TABLE move_state(active INTEGER CHECK(active IN (0,1)), receipt BLOB) STRICT"
                )
                candidate.execute("INSERT INTO move_state VALUES(0,?)", (binding,))
                assert records(candidate) == initial
    child = """
import fcntl, hashlib, os, sqlite3, sys
from pathlib import Path
source, target = map(Path, sys.argv[1:3])
blob, expected, boundary = bytes.fromhex(sys.argv[3]), bytes.fromhex(sys.argv[4]), sys.argv[5]
root = os.open(source, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
gate = os.open(source / 'locks/publication', os.O_RDONLY | os.O_NOFOLLOW)
fcntl.flock(gate, fcntl.LOCK_EX)
if boundary == 'locator':
    tmp = os.open(b'HANDOFF.tmp', os.O_WRONLY|os.O_EXCL|os.O_CREAT|os.O_NOFOLLOW, 0o400, dir_fd=root)
    assert os.write(tmp, blob) == len(blob)
    os.fsync(tmp)
    os.close(tmp)
    os.link(b'HANDOFF.tmp', b'HANDOFF', src_dir_fd=root, dst_dir_fd=root, follow_symlinks=False)
    os.fsync(root)
else:
    assert (source / 'HANDOFF').read_bytes() == blob
    file = os.open(b'metadata.sqlite3', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=root)
    with os.fdopen(file, 'rb') as stream:
        assert hashlib.sha256(stream.read()).digest() == expected
        if boundary == 'fence':
            assert os.fstat(file).st_mode & 0o777 == 0o600
            os.fchmod(file, 0o400)
            os.fsync(file)
            os.fsync(root)
        else:
            assert os.fstat(file).st_mode & 0o777 == 0o400
            db = sqlite3.connect(target, autocommit=True)
            db.execute('PRAGMA synchronous=EXTRA')
            db.execute('BEGIN IMMEDIATE')
            assert db.execute('UPDATE move_state SET active=1 WHERE active=0 AND receipt=?',(blob,)).rowcount==1
            db.execute('COMMIT')
os._exit(77)
"""

    def interrupt(boundary: str, dest: Path = target, blob: bytes = receipt) -> int:
        process = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                child,
                str(source),
                str(dest),
                blob.hex(),
                archive_hash.hex(),
                boundary,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        assert process.returncode in (1, 77), process.stderr
        if process.returncode == 1:
            assert (
                "AssertionError" in process.stderr
                or "FileExistsError" in process.stderr
            )
        return process.returncode

    def active(dest: Path) -> int:
        with closing(open_sql(dest, "ro")) as db:
            inspect(db)
            assert records(db) == initial
            return int(db.execute("SELECT active FROM move_state").fetchone()[0])

    assert active(target) == active(competitor) == 0
    assert interrupt("locator") == 77
    assert locator.read_bytes() == receipt and original.stat().st_mode & 0o777 == 0o600
    assert active(target) == 0
    assert interrupt("activate") == 1
    if stale_source:
        with PrivateStore.open(source, RepositoryId(REPO)) as old:
            assert old.register_workspace(WorkspaceId(B)).workspace == WorkspaceId(B)
        assert interrupt("fence") == 1
        assert original.stat().st_mode & 0o777 == 0o600
        assert locator.read_bytes() == receipt and active(target) == 0
        counted("changed unfenced v1 source refuses stale immutable handoff")
        return
    counted("locator-only crash leaves v1 writable and target inert")
    assert interrupt("fence") == 77
    assert original.stat().st_mode & 0o777 == 0o400 and active(target) == 0
    counted("fence crash leaves neither scratch authority writable")
    assert interrupt("activate", competitor, wire(other_control)) == 1
    assert active(competitor) == 0
    counted("competing handoff token refuses")
    assert interrupt("activate") == 77
    assert active(target) == 1 and active(competitor) == 0
    assert hashlib.sha256(original.read_bytes()).digest() == archive_hash
    read_only_version(original, 1)
    counted("activation response loss recovers same target with v1 byte preservation")


def main() -> None:
    fixtures = guard_root(Path(sys.argv[1]))
    with TemporaryDirectory(prefix="m23a-sql-", dir=fixtures) as folder:
        root = Path(folder)
        modeled(root / "operation.sqlite")
        migration(root)
        handoff_trial(root)
        stale = root / "stale"
        stale.mkdir()
        handoff_trial(stale, stale_source=True)
    print(json.dumps({"checked": CHECKS, "count": len(CHECKS)}))


if __name__ == "__main__":
    main()
