"""Run the pending-profile SQL/SQLite fault witness on disposable Btrfs fixtures."""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from fresh_v2_probe import connection, request_digest, stage, store_files
from native_probe import guard_root
from operation_vectors import REPO, SPACE
from yeokcham import codec, content
from yeokcham.detached_schema import DDL
from yeokcham.errors import Code, ContentError
from yeokcham.identities import SnapshotId

SCHEMA = DDL
QUALIFIED = "a34b4e2d75d646f5a2ec7baaf1f52cff6ae872847438cdbbed3a22408e22693b"
PEER = b"P" * 16
KEY = b"first"
BODY = b"bound pending witness"
tests = []


def make(parent):
    root = parent / "db"
    root.mkdir(mode=0o700)
    for entry in ("objects", "locks"):
        (root / entry).mkdir(mode=0o700)
    for entry in ("publication", "metadata-access"):
        (root / "locks" / entry).touch(mode=0o600)
    with closing(connection(root, "rwc")) as c:
        c.executescript(SCHEMA)
        c.execute("INSERT INTO repository VALUES(1,?,?)", (REPO, "detached-pending-v1"))
        c.executemany("INSERT INTO space(id) VALUES(?)", [(SPACE,), (PEER,)])
    return root


def inputs(identity, seq=None, version=0, space=SPACE, key=KEY):
    return (
        space,
        key,
        request_digest(space, version, seq, identity),
        version,
        seq,
        identity,
    )


def add(c, row, root=True):
    c.execute(
        "INSERT INTO save_request VALUES(?,?,?,?,?,?,'pending',NULL,NULL,NULL)", row
    )
    if root:
        c.execute("INSERT INTO root VALUES(?,?,?)", (row[0], row[1], row[5]))


def finish(c, row, seq=0, version=1, changed=1):
    return c.execute(
        "UPDATE save_request SET state='completed',changed=?,result_seq=?,result_version=? WHERE space=? AND key=?",
        (changed, seq, version, row[0], row[1]),
    ).rowcount


def rejected(c, label, fn):
    try:
        c.execute("BEGIN IMMEDIATE")
        fn()
        c.execute("COMMIT")
    except sqlite3.IntegrityError:
        if c.in_transaction:
            c.execute("ROLLBACK")
        tests.append(label)
    else:
        raise AssertionError(label)


def initial_object(root):
    objects = {}
    ident = content.write_content([BODY], objects.__setitem__)
    tree = codec.object_id(
        content.encode_tree([content.File(b"f", content.Mode.REGULAR, ident)])
    )
    return codec.object_id(content.encode_snapshot(content.TreeId(tree.raw))).raw


def put(root):
    with store_files(root) as files:
        return stage(files, BODY)


def inspect(root, state, row, available):
    with closing(connection(root, "rw")) as c:
        assert c.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        q = c.execute("SELECT * FROM save_request").fetchone()
        assert c.execute("SELECT * FROM root").fetchall() == (
            [] if state is None else [(row[0], row[1], row[5])]
        )
        if state is None:
            assert q is None
        else:
            assert q[:7] == (*row, state)
        assert c.execute(
            "SELECT version,cursor,next_seq FROM space WHERE id=?", (row[0],)
        ).fetchone() == ((1, 0, 1) if state == "completed" else (0, None, 0))
        assert c.execute("SELECT * FROM save").fetchall() == (
            [(row[0], 0, None, row[5], row[1])] if state == "completed" else []
        )
    with store_files(root) as files:
        try:
            content.Verifier(files.read).snapshot(SnapshotId(row[5]), max_file_bytes=0)
        except ContentError as e:
            assert e.code == Code.UNAVAILABLE and not available
        else:
            assert available


def child(root, when):
    row = inputs(initial_object(root))
    with closing(connection(root, "rw")) as c:
        c.execute("BEGIN IMMEDIATE")
        if when in ("same-key", "other-args"):
            prior = c.execute(
                "SELECT digest FROM save_request WHERE space=? AND key=?", row[:2]
            ).fetchone()
            if prior is None:
                add(c, row)
            else:
                assert prior == (row[2],)
            if when == "other-args":
                changed = inputs(bytes(32))
                assert prior is not None and prior != (changed[2],)
            c.execute("COMMIT")
            os._exit(73)
        add(c, row)
        if when == "pre-claim":
            os._exit(73)
        c.execute("COMMIT")
        if when == "claim":
            os._exit(73)
        if when == "stage":
            with store_files(root) as files:

                def cut(phase):
                    if phase == "temp-written":
                        os._exit(73)

                files.event = cut
                c.execute("PRAGMA foreign_keys=ON")
                content.write_content(
                    [BODY], lambda oid, raw: files.put(oid, len(raw), [raw])
                )
            raise AssertionError("stage hook")
        assert put(root) == row[5]
        if when == "objects":
            os._exit(73)
        if when == "busy":
            command = [
                sys.executable,
                "-B",
                "-c",
                "import sqlite3,sys; c=sqlite3.connect(sys.argv[1],autocommit=True); c.execute('BEGIN IMMEDIATE'); print('ready',flush=True); sys.stdin.readline()",
                str(root / "metadata.sqlite3"),
            ]
            with subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE
            ) as blocker:
                assert blocker.stdout.readline() == b"ready\n"
                c.execute("PRAGMA busy_timeout=1")
                try:
                    c.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError as error:
                    assert error.sqlite_errorcode == sqlite3.SQLITE_BUSY
                else:
                    raise AssertionError("writer not blocked")
                blocker.communicate(b"done\n", timeout=10)
            os._exit(73)
        c.execute("BEGIN IMMEDIATE")
        finish(c, row)
        if when == "pre-final":
            os._exit(73)
        if when in ("kill-sync", "ioerr-sync", "full-write"):
            suffix = "-journal" if when != "full-write" else ""
            os.environ["M1B1_FAULT_FILE"] = str(root / "metadata.sqlite3") + suffix
            os.environ["M1B1_FAULT_MODE"] = when
        try:
            c.execute("COMMIT")
        except sqlite3.Error as error:
            codes = {
                "ioerr-sync": sqlite3.SQLITE_IOERR,
                "full-write": sqlite3.SQLITE_FULL,
            }
            assert error.sqlite_errorcode & 255 == codes[when], error
            os._exit(74)
        os._exit(73)


def invariants(root):
    state = initial_object(root)
    row = inputs(state)
    with closing(connection(root, "rw")) as c:
        rejected(
            c,
            "root-only",
            lambda: c.execute("INSERT INTO root VALUES(?,?,?)", (SPACE, KEY, state)),
        )
        rejected(c, "request without root", lambda: add(c, row, False))

        def wrong_root():
            add(c, row, False)
            c.execute("INSERT INTO root VALUES(?,?,?)", (SPACE, KEY, b"x" * 32))

        rejected(c, "wrong root", wrong_root)
        c.execute("BEGIN IMMEDIATE")
        add(c, row)
        c.execute("COMMIT")
        rejected(c, "duplicate key", lambda: add(c, row))
        rejected(
            c,
            "changed digest",
            lambda: c.execute("UPDATE save_request SET digest=zeroblob(32)"),
        )
        rejected(
            c,
            "no pending Save",
            lambda: c.execute(
                "INSERT INTO save VALUES(?,?,NULL,?,?)", (SPACE, 0, state, KEY)
            ),
        )
        rejected(
            c,
            "cross-space Save",
            lambda: c.execute(
                "INSERT INTO save VALUES(?,?,NULL,?,?)", (PEER, 0, state, KEY)
            ),
        )
        rejected(c, "fabricated unchanged", lambda: finish(c, row, 0, 0, 0))
        rejected(c, "wrong result", lambda: finish(c, row, 1, 1))
        rejected(c, "wrong version", lambda: finish(c, row, 0, 3))
        rejected(
            c, "root update", lambda: c.execute("UPDATE root SET snapshot=zeroblob(32)")
        )
        rejected(c, "root delete", lambda: c.execute("DELETE FROM root"))
        rejected(
            c,
            "cursor update",
            lambda: c.execute("UPDATE space SET cursor=0 WHERE id=?", (SPACE,)),
        )
        rejected(
            c,
            "draft requires real Saves",
            lambda: c.execute(
                "INSERT INTO restore_draft VALUES(?,?,?,?,?,?,?,?,?,?)",
                (b"d" * 32, SPACE, b"d", 0, 0, 0, state, 0, state, b"\x00"),
            ),
        )
        stale = inputs(state, key=b"stale")
        c.execute("BEGIN IMMEDIATE")
        add(c, stale)
        c.execute("COMMIT")
        assert put(root) == state
        c.execute("BEGIN IMMEDIATE")
        finish(c, row)
        c.execute("COMMIT")
        assert c.execute(
            "SELECT version,cursor,next_seq FROM space WHERE id=?", (SPACE,)
        ).fetchone() == (1, 0, 1)
        assert c.execute(
            "SELECT * FROM save_request WHERE key=?", (KEY,)
        ).fetchone() == (*row, "completed", 1, 0, 1)
        rejected(
            c,
            "completed reset",
            lambda: c.execute(
                "UPDATE save_request SET state='pending' WHERE key=?", (KEY,)
            ),
        )
        rejected(c, "completed result mutation", lambda: finish(c, row))
        rejected(c, "request deletion", lambda: c.execute("DELETE FROM save_request"))
        rejected(
            c,
            "Save mutation",
            lambda: c.execute("UPDATE save SET snapshot=zeroblob(32)"),
        )
        rejected(c, "Save deletion", lambda: c.execute("DELETE FROM save"))
        rejected(c, "stale completion", lambda: finish(c, stale))
        assert c.execute(
            "SELECT state FROM save_request WHERE key=?", (b"stale",)
        ).fetchone() == ("pending",)
        assert c.execute(
            "SELECT snapshot FROM root WHERE key=?", (b"stale",)
        ).fetchone() == (state,)
        same = inputs(state, 0, 1, key=b"unchanged")
        c.execute("BEGIN IMMEDIATE")
        add(c, same)
        finish(c, same, 0, 1, 0)
        c.execute("COMMIT")
        assert c.execute("SELECT count(*) FROM save").fetchone() == (1,)
        assert c.execute(
            "SELECT version,cursor,next_seq FROM space WHERE id=?", (SPACE,)
        ).fetchone() == (1, 0, 1)
        draft = (b"d" * 32, SPACE, b"d", 1, 0, 1, state, 0, state, b"\x00")
        c.execute("INSERT INTO restore_draft VALUES(?,?,?,?,?,?,?,?,?,?)", draft)
        rejected(
            c,
            "draft cross-Space",
            lambda: c.execute(
                "INSERT INTO restore_draft VALUES(?,?,?,?,?,?,?,?,?,?)",
                (b"e" * 32, PEER, b"e", 0, 0, 0, state, 0, state, b"\x00"),
            ),
        )
        rejected(
            c,
            "draft mismatch",
            lambda: c.execute(
                "INSERT INTO restore_draft VALUES(?,?,?,?,?,?,?,?,?,?)",
                (b"e" * 32, SPACE, b"e", 1, 0, 1, state, 0, b"x" * 32, b"\x00"),
            ),
        )
        c.execute("INSERT INTO draft_close VALUES(?)", (b"d" * 32,))
        assert c.execute("SELECT count(*) FROM root").fetchone() == (3,)
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    # A split schema with an optional completion child may permit a committed
    # Save with no completion. An eventual B design needs the reciprocal edge.
    with closing(sqlite3.connect(":memory:", autocommit=True)) as c:
        c.executescript("""PRAGMA foreign_keys=ON;
          CREATE TABLE intent(key PRIMARY KEY);
          CREATE TABLE save(id PRIMARY KEY,key REFERENCES intent(key));
          CREATE TABLE completion(key PRIMARY KEY REFERENCES intent(key),id REFERENCES save(id));
          INSERT INTO intent VALUES(1); INSERT INTO save VALUES(1,1);""")
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("SELECT count(*) FROM completion").fetchone() == (0,)


def qualify(base, library):
    assert hashlib.sha256(SCHEMA.encode()).hexdigest() == QUALIFIED
    with tempfile.TemporaryDirectory(dir=guard_root(base)) as d:
        invariants(make(Path(d)))
    modes = [
        ("pre-claim", None, False, 73),
        ("claim", "pending", False, 73),
        ("stage", "pending", False, 73),
        ("objects", "pending", True, 73),
        ("pre-final", "pending", True, 73),
        ("kill-sync", "pending", True, -9),
        ("ioerr-sync", "pending", True, 74),
        ("full-write", "pending", True, 74),
        ("busy", "pending", True, 73),
        ("reply", "completed", True, 73),
    ]
    for case, expected, available, code in modes:
        with tempfile.TemporaryDirectory(dir=guard_root(base)) as d:
            root = make(Path(d))
            child = subprocess.run(
                [sys.executable, "-B", __file__, "child", str(root), case],
                check=False,
                env={**os.environ, "LD_PRELOAD": str(library)},
                capture_output=True,
                timeout=20,
            )
            assert child.returncode == code, (case, child.returncode, child.stderr)
            if case in ("kill-sync", "ioerr-sync", "full-write"):
                assert b"injected" in child.stderr
            row = inputs(initial_object(root))
            inspect(root, expected, row, available)
            if expected == "pending":
                assert put(root) == row[5]
                with closing(connection(root, "rw")) as c:
                    c.execute("BEGIN IMMEDIATE")
                    finish(c, row)
                    c.execute("COMMIT")
                inspect(root, "completed", row, True)
    with tempfile.TemporaryDirectory(dir=guard_root(base)) as d:
        root = make(Path(d))
        command = [sys.executable, "-B", __file__, "child", str(root)]
        first = subprocess.Popen([*command, "same-key"])
        second = subprocess.Popen([*command, "same-key"])
        assert first.wait(timeout=15) == second.wait(timeout=15) == 73
        assert (
            subprocess.run([*command, "other-args"], check=False, timeout=15).returncode
            == 73
        )
        row = inputs(initial_object(root))
        inspect(root, "pending", row, False)
        assert put(root) == row[5]
        with closing(connection(root, "rw")) as c:
            c.execute("BEGIN IMMEDIATE")
            finish(c, row)
            c.execute("COMMIT")
        inspect(root, "completed", row, True)
        physical = root / "objects" / row[5].hex()
        raw = physical.read_bytes()
        physical.unlink()
        inspect(root, "completed", row, False)
        physical.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        with store_files(root) as files:
            try:
                content.Verifier(files.read).snapshot(
                    SnapshotId(row[5]), max_file_bytes=0
                )
            except ContentError as error:
                assert error.code == Code.INTEGRITY
            else:
                raise AssertionError("corrupt completed object admitted")
    print(
        json.dumps(
            {
                "concurrent_claimants": 2,
                "completed_damage_detected": 2,
                "sql_negative": tests,
                "process_cases": [m[0] for m in modes],
                "split_optional_edge_counterexample": True,
            }
        )
    )


def main(base):
    report = (
        Path(__file__).resolve().parents[3] / "docs/v2/implementation/M1B1_REPORT.md"
    )
    match = re.search(
        r"### `commit_fault\.c`\s+```c\n(.*?)\n```", report.read_text(), re.DOTALL
    )
    assert match is not None
    with tempfile.TemporaryDirectory(prefix="pending-sqlite-shim-") as tmp:
        source, binary = Path(tmp) / "fault.c", Path(tmp) / "fault.so"
        source.write_text(match[1] + "\n")
        subprocess.run(
            [
                "cc",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-shared",
                "-fPIC",
                source,
                "-ldl",
                "-o",
                binary,
            ],
            check=True,
            timeout=30,
        )
        qualify(base, binary)


if __name__ == "__main__":
    if sys.argv[1] == "child":
        child(Path(sys.argv[2]), sys.argv[3])
    else:
        main(Path(sys.argv[1]))
