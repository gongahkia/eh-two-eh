"""Fresh profile for pre-executable restore operation ownership and progress."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_plan_schema
from .private_schema import schema_rows

PROFILE = "attached-operation-tracking-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-operation-tracking-v1\n"

_OPERATIONS = """
CREATE TABLE restore_operation(
    id BLOB PRIMARY KEY CHECK(length(id)=16),
    intent BLOB NOT NULL UNIQUE REFERENCES restore_plan_intent(id),
    first_serial INTEGER NOT NULL CHECK(first_serial=0),
    FOREIGN KEY(id,first_serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE TABLE restore_operation_event(
    operation BLOB NOT NULL REFERENCES restore_operation(id),
    serial INTEGER NOT NULL CHECK(serial>=0),
    action TEXT NOT NULL,
    phase TEXT NOT NULL,
    reason TEXT,
    PRIMARY KEY(operation,serial),
    CHECK(CASE action
        WHEN 'start' THEN serial=0 AND phase='pending-preparation' AND reason IS NULL
        WHEN 'pause' THEN serial>0 AND phase='paused' AND reason IS 'requested'
        WHEN 'retry' THEN serial>0 AND (
            (phase='pending-preparation' AND reason IS NULL)
            OR (phase='paused' AND reason IS NOT NULL AND reason IN (
                'space-changed','attachment-unavailable','state-unavailable',
                'state-invalid','state-unverified'
            ))
        )
        ELSE 0 END)
) STRICT;
CREATE TRIGGER restore_operation_next_event BEFORE INSERT ON restore_operation_event
WHEN NEW.serial>0 AND NOT EXISTS(
    SELECT 1 FROM restore_operation_event previous
    WHERE previous.operation=NEW.operation AND previous.serial=NEW.serial-1
      AND (NEW.action='retry' OR previous.phase='pending-preparation')
)
BEGIN SELECT RAISE(ABORT,'restore operation event needs its exact predecessor'); END;
CREATE TRIGGER restore_operation_no_update BEFORE UPDATE ON restore_operation
BEGIN SELECT RAISE(ABORT,'immutable restore owner'); END;
CREATE TRIGGER restore_operation_no_delete BEFORE DELETE ON restore_operation
BEGIN SELECT RAISE(ABORT,'retained restore owner'); END;
CREATE TRIGGER restore_operation_event_no_update BEFORE UPDATE ON restore_operation_event
BEGIN SELECT RAISE(ABORT,'immutable restore progress'); END;
CREATE TRIGGER restore_operation_event_no_delete BEFORE DELETE ON restore_operation_event
BEGIN SELECT RAISE(ABORT,'retained restore progress'); END;
"""
DDL = (
    restore_plan_schema.DDL.replace(f"'{restore_plan_schema.PROFILE}'", f"'{PROFILE}'")
    + _OPERATIONS
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
