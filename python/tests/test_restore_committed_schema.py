import sqlite3
from contextlib import closing

import pytest
from yeokcham import restore_committed_schema


def test_regular_save_keeps_its_request_origin_and_advances_the_allocator():
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA recursive_triggers=ON")
        restore_committed_schema.install(db)
        space, key, state = b"s" * 16, b"ordinary", b"t" * 32
        db.execute("INSERT INTO space(id) VALUES(?)", (space,))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO save(space,seq,parent,snapshot) VALUES(?,0,NULL,?)",
                (space, state),
            )
        db.execute("BEGIN")
        db.execute(
            "INSERT INTO save_request VALUES(?,?,?,0,NULL,?,'pending',NULL,NULL,NULL)",
            (space, key, b"d" * 32, state),
        )
        db.execute("INSERT INTO root VALUES(?,?,?)", (space, key, state))
        db.execute(
            "UPDATE save_request SET state='completed',changed=1,result_seq=0,result_version=1"
        )
        db.execute("COMMIT")
        assert db.execute(
            "SELECT seq,key,restore_operation FROM save WHERE space=?", (space,)
        ).fetchall() == [(0, key, None)]
        assert db.execute(
            "SELECT cursor,version,next_seq FROM space WHERE id=?", (space,)
        ).fetchone() == (0, 1, 1)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
