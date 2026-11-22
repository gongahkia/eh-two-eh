"""Disposable SQL ownership and migration-boundary reference tests."""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from recovery_probe import digest, metadata, oracle, primitives, transition
from yeokcham import codec, content
from yeokcham.errors import Code, ContentError
from yeokcham.identities import RepositoryId, SnapshotId, WorkspaceId
from yeokcham.private_store import PrivateStore, StoreError

REPO = RepositoryId(bytes.fromhex("a5" * 32))
SPACE = WorkspaceId(bytes.fromhex("c2" * 16))


def constraints(root):
    path = root / "constraints.sqlite"
    with closing(oracle(path)) as db:
        for statement in [
            "UPDATE intent SET key='changed' WHERE op=1",
            "DELETE FROM pin WHERE op=1 AND role='safety'",
            "UPDATE progress SET phase='Materialized',serial=1 WHERE op=1",
            "UPDATE progress SET phase='Applying',serial=2 WHERE op=1",
        ]:
            try:
                db.execute(statement)
            except sqlite3.IntegrityError:
                pass
            else:
                raise AssertionError(statement)
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT INTO intent VALUES(2,'space','new-key',?)", (digest(b"other"),)
        )
        try:
            db.execute("INSERT INTO progress VALUES(2,'space','Prepared',0)")
        except sqlite3.IntegrityError:
            db.execute("ROLLBACK")
        else:
            raise AssertionError("second active owner admitted")
        db.execute(
            "INSERT INTO intent VALUES(3,'independent','new-key',?)",
            (digest(b"other"),),
        )
        db.execute("INSERT INTO progress VALUES(3,'independent','Prepared',0)")
        assert transition(db, "Applying", 0) == 1
        assert transition(db, "Applying", 0) == 0
        assert transition(db, "Paused", 1) == 1
    return metadata(path)


def stable_rows(db):
    return {
        table: tuple(db.execute(f"SELECT * FROM {table} ORDER BY 1,2").fetchall())
        for table in ("repository", "workspace", "capture", "request", "root")
    }


def old_store(path):
    with PrivateStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        for i, data in enumerate((b"first State", b"later State")):
            objects = {}
            cid = content.write_content([data], objects.__setitem__)
            tree = content.encode_tree(
                [content.File(b"fixture", content.Mode.REGULAR, cid)]
            )
            oid = codec.object_id(tree)
            objects[oid] = tree
            snapshot = content.encode_snapshot(content.TreeId(oid.raw))
            stored = codec.object_id(snapshot)
            objects[stored] = snapshot
            state = store.workspace(SPACE)
            store.append_capture(
                SPACE,
                SnapshotId(stored.raw),
                objects.get,
                expected=state,
                key=f"save-{i}".encode(),
            )
        try:
            store.append_capture(
                SPACE,
                SnapshotId(digest(b"missing State")),
                lambda _: None,
                expected=store.workspace(SPACE),
                key=b"pending-save",
            )
        except ContentError as error:
            assert error.code == Code.UNAVAILABLE
        else:
            raise AssertionError("missing closure was captured")
        roots = store.verify_roots()
        assert roots.completed == 2 and roots.pending == roots.incomplete_pending == 1


def migration_trial(root, safety):
    old_store(root / "store")
    path = root / "store/metadata.sqlite3"
    with closing(sqlite3.connect(path, autocommit=True)) as db:
        initial = stable_rows(db)
    # Model only a version transition with transactional DDL. This is not
    # the production migration or a proposed partial authoritative schema.
    program = """
import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1], autocommit=True)
c.execute('PRAGMA cache_size=1')
c.execute('PRAGMA synchronous=EXTRA')
c.execute('BEGIN IMMEDIATE')
c.execute('CREATE TABLE scratch_migration_spill(item BLOB) STRICT')
c.execute('PRAGMA user_version=2')
for _ in range(32):
    c.execute('INSERT INTO scratch_migration_spill VALUES(zeroblob(32768))')
if sys.argv[2] == 'commit':
    c.execute('COMMIT')
os._exit(77)
"""
    exited = subprocess.run(
        [sys.executable, "-B", "-c", program, str(path), safety],
        check=False,
        timeout=15,
    )
    assert exited.returncode == 77
    version_after_death = int.from_bytes(path.read_bytes()[60:64], "big")
    journal = path.with_name(path.name + "-journal")
    had_hot_journal = journal.exists()
    try:
        with PrivateStore.open(path.parent, REPO) as old:
            assert old.verify_roots().completed == 2
        old_reader = "admitted"
    except StoreError as error:
        assert error.code == "InvalidStore" and "version" in str(error)
        old_reader = "refused-version"
    if version_after_death == 2:
        assert old_reader == "refused-version"
    with closing(sqlite3.connect(path, autocommit=True)) as reader:
        actual = reader.execute("PRAGMA user_version").fetchone()[0]
        assert actual == (2 if safety == "commit" else 1)
        assert reader.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert reader.execute("PRAGMA foreign_key_check").fetchall() == []
        assert stable_rows(reader) == initial
    if safety != "commit":
        with PrivateStore.open(path.parent, REPO) as old:
            assert old.verify_roots().completed == 2
    return {
        "case": safety,
        "raw_header_after_death": version_after_death,
        "hot_journal": had_hot_journal,
        "old_reader": old_reader,
        "recovered_version": actual,
        "retained_v1_rows": {name: len(rows) for name, rows in initial.items()},
    }


def main():
    fixtures = primitives.guard_root(sys.argv[1])
    with TemporaryDirectory(prefix="m22-schema-", dir=fixtures) as tmp:
        root = Path(tmp)
        print(json.dumps({"constraints": constraints(root)}))
        for case in ("abort", "commit"):
            trial = root / case
            trial.mkdir()
            print(json.dumps(migration_trial(trial, case)))


if __name__ == "__main__":
    main()
