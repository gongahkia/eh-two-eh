"""Fresh profile for append-only restore State retention."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_operation_schema
from .private_schema import schema_rows

PROFILE = "attached-retention-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-retention-v1\n"

_RETENTION = """
CREATE TABLE restore_retention(
    operation BLOB NOT NULL REFERENCES restore_operation(id),
    key BLOB NOT NULL CHECK(length(key) BETWEEN 1 AND 128),
    serial INTEGER NOT NULL CHECK(serial>=0),
    baseline BLOB NOT NULL CHECK(length(baseline)=32),
    target BLOB NOT NULL CHECK(length(target)=32),
    working BLOB NOT NULL CHECK(length(working)=32),
    PRIMARY KEY(operation,key),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
) STRICT;
CREATE TRIGGER restore_retention_scope BEFORE INSERT ON restore_retention
WHEN NOT EXISTS(
    SELECT 1 FROM restore_operation o JOIN restore_plan_intent p ON p.id=o.intent
    WHERE o.id=NEW.operation AND p.source_state=NEW.baseline AND p.target_state=NEW.target
      AND NEW.serial=(SELECT max(e.serial) FROM restore_operation_event e WHERE e.operation=o.id)
)
BEGIN SELECT RAISE(ABORT,'restore retention needs exact owner, roots, and progress'); END;
CREATE TRIGGER restore_retention_no_update BEFORE UPDATE ON restore_retention
BEGIN SELECT RAISE(ABORT,'immutable restore retention'); END;
CREATE TRIGGER restore_retention_no_delete BEFORE DELETE ON restore_retention
BEGIN SELECT RAISE(ABORT,'immutable restore retention'); END;
"""
DDL = (
    restore_operation_schema.DDL.replace(
        f"'{restore_operation_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + _RETENTION
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
