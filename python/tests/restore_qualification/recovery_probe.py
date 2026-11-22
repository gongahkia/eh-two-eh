"""N01–N15 reference witnesses. Run only against new disposable fixtures."""

import argparse
import errno
import hashlib
import importlib
import json
import os
import select
import signal
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_qualification"))
primitives = importlib.import_module("native_probe")

O, T, U = b"original\n", b"target\n", b"external\n"


def digest(raw):
    return hashlib.sha256(raw).digest()


def proof(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        payload = os.readlink(os.fsencode(path))
    elif stat.S_ISREG(info.st_mode):
        payload = path.read_bytes()
    else:
        payload = b""
    return {
        "native": [
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_size,
            info.st_mtime_ns,
        ],
        "bytes": payload.hex(),
        "sha256": digest(payload).hex(),
    }


def durable_file(path, data):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    with primitives.opened(path.parent) as parent:
        os.fsync(parent)


def exchange(root, library, name="f"):
    native = primitives.Native(library)
    with (
        primitives.opened(root / "live") as live,
        primitives.opened(root / "stage") as stage,
    ):
        native.move(
            stage, os.fsencode(name), live, os.fsencode(name), primitives.EXCHANGE
        )


def publish(root, library):
    native = primitives.Native(library)
    with primitives.opened(root) as parent:
        native.move(parent, b"stage", parent, b"destination")


def flush_sides(root):
    for directory in ("live", "stage"):
        with primitives.opened(root / directory) as parent:
            os.fsync(parent)


def child(root, library, phase):
    root = primitives.guard_root(root)
    if phase == "exchange":
        exchange(root, library)
    if phase == "publish":
        publish(root, library)
    print(phase, flush=True)
    signal.pause()


def kill_at(root, library, phase):
    argv = [sys.executable, "-B", __file__, "--child", str(root), str(library), phase]
    with subprocess.Popen(argv, stdout=subprocess.PIPE) as process:
        try:
            assert select.select([process.stdout], [], [], 10)[0]
            assert process.stdout.readline().decode().strip() == phase
            process.kill()
            assert process.wait(timeout=10) == -signal.SIGKILL
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)


def oracle(path):
    db = sqlite3.connect(path, autocommit=True)
    db.execute("PRAGMA foreign_keys=ON")
    assert db.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
    db.execute("PRAGMA synchronous=EXTRA")
    db.executescript("""
        CREATE TABLE intent(op INTEGER PRIMARY KEY, space TEXT NOT NULL, key TEXT NOT NULL,
           argument BLOB NOT NULL CHECK(length(argument)=32), UNIQUE(space,key), UNIQUE(op,space)) STRICT;
        CREATE TABLE progress(op INTEGER PRIMARY KEY, space TEXT NOT NULL,
           phase TEXT NOT NULL CHECK(phase IN ('Prepared','Applying','Paused','Materialized','Committed','Completed')),
           serial INTEGER NOT NULL CHECK(serial>=0),
           FOREIGN KEY(op,space) REFERENCES intent(op,space)) STRICT;
        CREATE UNIQUE INDEX one_active ON progress(space) WHERE phase!='Completed';
        CREATE TABLE pin(op INTEGER NOT NULL REFERENCES intent(op), role TEXT NOT NULL
           CHECK(role IN ('safety','target')), digest BLOB NOT NULL CHECK(length(digest)=32),
           PRIMARY KEY(op,role)) STRICT;
        CREATE TABLE result(op INTEGER PRIMARY KEY REFERENCES intent(op), digest BLOB NOT NULL
           CHECK(length(digest)=32)) STRICT;
        CREATE TRIGGER intent_fixed BEFORE UPDATE ON intent BEGIN SELECT RAISE(ABORT, 'immutable intent'); END;
        CREATE TRIGGER retain_pin BEFORE DELETE ON pin BEGIN SELECT RAISE(ABORT, 'retained pin'); END;
        CREATE TRIGGER forward BEFORE UPDATE ON progress WHEN
           NEW.op != OLD.op OR NEW.space != OLD.space OR NEW.serial != OLD.serial+1 OR NOT (
           (OLD.phase='Prepared' AND NEW.phase='Applying') OR
           (OLD.phase='Applying' AND NEW.phase IN ('Paused','Applying','Materialized')) OR
           (OLD.phase='Materialized' AND NEW.phase IN ('Paused','Committed')) OR
           (OLD.phase='Committed' AND NEW.phase='Completed'))
           BEGIN SELECT RAISE(ABORT, 'illegal progress'); END;
    """)
    db.execute("BEGIN IMMEDIATE")
    db.execute("INSERT INTO intent VALUES(1,'space','original-key',?)", (digest(T),))
    db.executemany(
        "INSERT INTO pin VALUES(1,?,?)", [("safety", digest(O)), ("target", digest(T))]
    )
    db.execute("INSERT INTO progress VALUES(1,'space','Prepared',0)")
    db.execute("COMMIT")
    return db


def transition(db, phase, expected):
    return db.execute(
        "UPDATE progress SET phase=?, serial=serial+1 WHERE op=1 AND serial=?",
        (phase, expected),
    ).rowcount


def metadata(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        row = db.execute("SELECT phase,serial FROM progress WHERE op=1").fetchone()
        roots = db.execute(
            "SELECT role,hex(digest) FROM pin WHERE op=1 ORDER BY role"
        ).fetchall()
        result = db.execute("SELECT hex(digest) FROM result WHERE op=1").fetchone()
        assert roots == [
            (name, digest(raw).hex().upper())
            for name, raw in [("safety", O), ("target", T)]
        ]
        return {"phase_serial": row, "pins": roots, "result": result}


def start_pair(root):
    (root / "live").mkdir()
    (root / "stage").mkdir()
    durable_file(root / "live/f", O)
    durable_file(root / "stage/f", T)


def pair(root):
    return [proof(root / side / "f") for side in ("live", "stage")]


def physical_pair_case(root, library, case):
    start_pair(root)
    path = root / "reference.sqlite"
    db = oracle(path)
    try:
        orig, target = pair(root)
        if case == "N01":
            kill_at(root, library, "staged")
            assert pair(root) == [orig, target]
        else:
            assert transition(db, "Applying", 0) == 1
            if case == "N03":
                durable_file(root / "live/g", O)
                durable_file(root / "stage/g", T)
            if case == "N05":
                with primitives.opened(root / "live/f", os.O_RDWR) as old:
                    exchange(root, library)
                    stamp = os.fstat(old)
                    assert os.pwrite(old, U, 0) == len(U)
                    os.utime(old, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                    after = os.fstat(old)
                    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
                        stamp.st_ino,
                        stamp.st_size,
                        stamp.st_mtime_ns,
                    )
            elif case in {"N02", "N03"}:
                kill_at(root, library, "exchange")
            else:
                exchange(root, library)
            if case == "N04":
                (root / "live/f").write_bytes(U)
            if case == "N13":
                installed = root / "live/f"
                stamp = installed.stat()
                os.utime(
                    installed, ns=(stamp.st_atime_ns, stamp.st_mtime_ns - 1_000_000)
                )
                changed = installed.stat()
                assert (
                    installed.read_bytes() == T
                    and changed.st_mtime_ns != stamp.st_mtime_ns
                )
                installed.write_bytes(b"T" + T[1:])
                os.utime(installed, ns=(stamp.st_atime_ns, changed.st_mtime_ns))
                assert installed.stat().st_mtime_ns == changed.st_mtime_ns
                assert installed.read_bytes() != T
            installed, retained = pair(root)
            assert installed["native"][:2] == target["native"][:2]
            assert retained["native"][:2] == orig["native"][:2]
            assert bytes.fromhex(installed["bytes"]) == {
                "N04": U,
                "N13": b"T" + T[1:],
            }.get(case, T)
            assert bytes.fromhex(retained["bytes"]) == (U if case == "N05" else O)
            if case == "N03":
                assert (root / "live/g").read_bytes() == O
                assert (root / "stage/g").read_bytes() == T
            if case == "N02":
                assert transition(db, "Applying", 0) == 0
                assert metadata(path)["phase_serial"] == ("Applying", 1)
        return {
            "before": [orig, target],
            "after": pair(root),
            "second": [proof(root / d / "g") for d in ("live", "stage")]
            if case == "N03"
            else [],
            "sql": metadata(path),
        }
    finally:
        db.close()


def different_store_race(root, library):
    stores = [root / "store-a.sqlite", root / "store-b.sqlite"]
    for path in stores:
        db = oracle(path)
        try:
            assert transition(db, "Applying", 0) == 1
        finally:
            db.close()
    races = primitives.concurrent(root, library)
    return {
        "native_races": races,
        "separate_sql_oracles": [metadata(path) for path in stores],
    }


def publication_case(root, library, case):
    stage = root / "stage"
    stage.mkdir()
    durable_file(stage / "member", T)
    with primitives.opened(root) as parent:
        os.fsync(parent)
    if case == "N12":
        existing = root / "destination"
        existing.mkdir()
        with primitives.opened(existing) as previous:
            identity = os.fstat(previous).st_ino
            assert (
                primitives.refused(lambda: publish(root, library), errno.EEXIST)
                == "EEXIST"
            )
            assert os.fstat(previous).st_ino == existing.stat().st_ino == identity
            assert os.listdir(previous) == []
            assert (stage / "member").read_bytes() == T
        return {"existing_inode": identity, "stage": proof(stage / "member")}
    db_path = root / "reference.sqlite"
    with closing(oracle(db_path)) as db:
        assert transition(db, "Applying", 0) == 1
    owned = stage.stat().st_ino
    if case == "N09":
        kill_at(root, library, "publish")
        actual = root / "destination"
        assert not stage.exists() and actual.stat().st_ino == owned
        assert (actual / "member").read_bytes() == T
        return {
            "owned_inode": owned,
            "installed": proof(actual / "member"),
            "sql": metadata(db_path),
        }
    publish(root, library)
    dest = root / "destination"
    dest.rename(root / "moved")
    dest.mkdir()
    durable_file(dest / "member", U)
    assert (root / "moved").stat().st_ino == owned != dest.stat().st_ino
    assert (root / "moved/member").read_bytes() == T
    return {
        "owned_inode": owned,
        "moved": proof(root / "moved/member"),
        "foreign": proof(dest / "member"),
        "sql": metadata(db_path),
    }


def readonly_after_commit(root, library):
    start_pair(root)
    exchange(root, library)
    flush_sides(root)
    path = root / "reference.sqlite"
    with closing(oracle(path)) as db:
        assert transition(db, "Applying", 0)
        assert transition(db, "Materialized", 1)
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO result VALUES(1,?)", (digest(T),))
        assert transition(db, "Committed", 2)
        db.execute("COMMIT")
    (root / "live/f").write_bytes(U)
    after = pair(root)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as reader:
        assert reader.execute(
            "SELECT r.digest FROM result r JOIN intent i USING(op) WHERE i.space='space' AND i.key='original-key'"
        ).fetchone() == (digest(T),)
    assert pair(root) == after
    return {"after_later_edit": after, "sql": metadata(path)}


def stale_shared_reference(root, library):
    start_pair(root)
    exchange(root, library)
    flush_sides(root)
    path = root / "reference.sqlite"
    with closing(oracle(path)) as db:
        assert transition(db, "Applying", 0)
        assert transition(db, "Materialized", 1)
        db.execute("CREATE TABLE head(id BLOB NOT NULL CHECK(length(id)=32)) STRICT")
        expected = digest(b"original accepted head")
        db.execute("INSERT INTO head VALUES(?)", (digest(b"later accepted head"),))
        db.execute("BEGIN IMMEDIATE")
        changed = db.execute("UPDATE head SET id=? WHERE id=?", (digest(T), expected))
        assert changed.rowcount == 0
        db.execute("ROLLBACK")
        (root / "live/f").write_bytes(U)
        assert transition(db, "Paused", 2)
    return {
        "after_later_edit": pair(root),
        "sql": metadata(path),
        "model_only_shared_head": True,
    }


def structural_fixture(root, library):
    original, stage = root / "original", root / "stage"
    durable_file(original, O)
    stage.mkdir()
    (stage / "empty").mkdir()
    marker = os.fsencode(stage) + b"/run-\xff"
    binary = bytes(range(256)) * 512
    durable_file(Path(os.fsdecode(marker)), binary)
    os.chmod(marker, 0o755)
    with primitives.opened(marker, os.O_RDONLY | os.O_NOFOLLOW) as executable:
        os.fsync(executable)
    os.symlink(b"missing-\xff\n", os.fsencode(stage) + b"/link")
    with (
        primitives.opened(stage / "empty") as empty,
        primitives.opened(stage) as contents,
    ):
        os.fsync(empty)
        os.fsync(contents)
    prior, target = original.stat().st_ino, stage.stat().st_ino
    with primitives.opened(root) as parent:
        primitives.Native(library).move(
            parent, b"stage", parent, b"original", primitives.EXCHANGE
        )
        os.fsync(parent)
    assert stage.stat().st_ino == prior and stage.read_bytes() == O
    assert original.stat().st_ino == target
    regular = os.fsencode(original) + b"/run-\xff"
    with open(regular, "rb") as file:
        assert file.read() == binary
        assert os.fstat(file.fileno()).st_mode & 0o111
    assert os.readlink(os.fsencode(original) + b"/link") == b"missing-\xff\n"
    assert list((original / "empty").iterdir()) == []
    return {
        "regular_sha256": digest(binary).hex(),
        "length": len(binary),
        "retained": proof(stage),
        "root_inodes": [prior, target],
    }


def fault_after_exchange(root, library):
    start_pair(root)
    path = root / "reference.sqlite"
    with closing(oracle(path)) as db:
        assert transition(db, "Applying", 0)
    exchange(root, library)
    before = pair(root)
    with (
        primitives.opened(root / "live") as parent,
        patch(
            "os.fsync",
            side_effect=OSError(errno.EIO, "injected directory flush error"),
        ) as flush,
    ):
        assert primitives.refused(lambda: os.fsync(parent), errno.EIO) == "EIO"
        flush.assert_called_once_with(parent)
    assert pair(root) == before and metadata(path)["phase_serial"] == ("Applying", 1)
    (root / "capacity").mkdir()
    probe = """
import errno, os, sys
with open(sys.argv[1], "wb", buffering=0) as file:
    try:
        for _ in range(4):
            file.write(bytes(65536))
    except OSError as error:
        assert error.errno == errno.ENOSPC
    else:
        raise AssertionError("fixture did not exhaust its mount")
"""
    subprocess.run(
        [
            "unshare",
            "-Ur",
            "-m",
            "--propagation",
            "private",
            "--",
            "sh",
            "-c",
            'mount -t tmpfs -o size=64k tmpfs "$1" && "$2" -B -c "$3" "$1/fixture"',
            "sh",
            str(root / "capacity"),
            sys.executable,
            probe,
        ],
        check=True,
        timeout=15,
    )
    return {
        "retained_pair": before,
        "injected_flush": "EIO",
        "scratch_tmpfs": "ENOSPC",
        "sql": metadata(path),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path)
    parser.add_argument("root", type=primitives.guard_root)
    parser.add_argument("other", type=primitives.guard_root)
    args = parser.parse_args()
    native = primitives.Native(args.library)
    for num in range(1, 16):
        case = f"N{num:02}"
        with TemporaryDirectory(prefix=case + "-", dir=args.root) as directory:
            root = Path(directory)
            if num in (1, 2, 3, 4, 5, 13):
                result = physical_pair_case(root, args.library, case)
            elif num in (9, 10, 12):
                result = publication_case(root, args.library, case)
            elif num == 6:
                result = stale_shared_reference(root, args.library)
            elif num == 7:
                result = readonly_after_commit(root, args.library)
            elif num == 8:
                result = different_store_race(root, args.library)
            elif num == 11:
                for name in ("alias", "binding", "cross"):
                    (root / name).mkdir()
                result = {
                    "bind": primitives.bind_mount(root / "alias", args.library),
                    "binding": primitives.anchored_boundaries(root / "binding", native),
                    "cross": primitives.cross_mount(root / "cross", args.other, native),
                }
            elif num == 14:
                result = structural_fixture(root, args.library)
            else:
                result = fault_after_exchange(root, args.library)
            print(json.dumps({"case": case, "reference": result}), flush=True)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        child(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
    else:
        main()
