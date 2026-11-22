"""Fresh profile for safe cancellation and terminal retention of Prepared work."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_completed_schema
from .private_schema import schema_rows

PROFILE = "attached-cancelled-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-cancelled-v1\n"

_CANCELLATION = """
CREATE TABLE restore_cancelled(
    operation BLOB PRIMARY KEY REFERENCES restore_prepared(operation),
    serial INTEGER NOT NULL CHECK(serial>0),
    prepared_serial INTEGER NOT NULL CHECK(prepared_serial>0 AND prepared_serial<serial),
    plan BLOB NOT NULL REFERENCES restore_staged(id),
    generation BLOB NOT NULL CHECK(length(generation) BETWEEN 1 AND 256),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;

CREATE VIEW restore_cancelled_pin AS
    SELECT r.operation,r.role,r.root FROM restore_operation_root r
    JOIN restore_cancelled c USING(operation)
    JOIN restore_operation_event e ON e.operation=c.operation AND e.serial=c.serial
    WHERE e.action='cancel';

CREATE TRIGGER restore_cancelled_scope BEFORE INSERT ON restore_cancelled
WHEN NOT EXISTS(
    SELECT 1 FROM restore_active_owner p JOIN restore_staged s USING(operation)
    JOIN restore_operation o ON o.id=p.operation
    JOIN restore_plan_intent i ON i.id=o.intent
    JOIN space w ON w.id=p.space
    JOIN restore_operation_event e ON e.operation=p.operation AND e.serial=NEW.serial-1
    WHERE p.operation=NEW.operation AND p.serial=NEW.prepared_serial
      AND s.id=p.plan AND s.id=NEW.plan AND s.generation=NEW.generation AND i.space=w.id
      AND w.version=i.expected_version AND w.cursor=i.source_seq
      AND w.next_seq IS CASE WHEN p.reserved_seq IS NULL THEN i.expected_next
                             WHEN p.reserved_seq=9223372036854775806 THEN NULL
                             ELSE p.reserved_seq+1 END
      AND e.phase='prepared'
      AND e.serial=(SELECT max(x.serial) FROM restore_operation_event x WHERE x.operation=p.operation)
      AND NOT EXISTS(SELECT 1 FROM restore_applying a WHERE a.operation=p.operation)
)
BEGIN SELECT RAISE(ABORT,'Cancelled needs its exact unmoved Prepared owner'); END;
CREATE TRIGGER restore_cancelled_no_update BEFORE UPDATE ON restore_cancelled
BEGIN SELECT RAISE(ABORT,'immutable cancellation receipt'); END;
CREATE TRIGGER restore_cancelled_no_delete BEFORE DELETE ON restore_cancelled
BEGIN SELECT RAISE(ABORT,'retained cancellation receipt'); END;
CREATE TRIGGER restore_cancelled_close_retention BEFORE INSERT ON restore_retention
WHEN EXISTS(SELECT 1 FROM restore_cancelled WHERE operation=NEW.operation)
BEGIN SELECT RAISE(ABORT,'Cancelled restore retention is closed'); END;
"""

_PAUSED = "THEN serial>0 AND phase='paused' AND reason IS NOT NULL AND reason IN ("

DDL = (
    restore_completed_schema.DDL.replace(
        f"'{restore_completed_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        "WHERE d.operation=p.operation AND e.action='complete');",
        "WHERE d.operation=p.operation AND e.action='complete')\n"
        "      AND NOT EXISTS(SELECT 1 FROM restore_cancelled c\n"
        "          JOIN restore_operation_event e USING(operation,serial)\n"
        "          WHERE c.operation=p.operation AND e.action='cancel');",
        1,
    )
    .replace(
        "FROM restore_prepared p JOIN restore_operation_event e USING(operation,serial)\n"
        "    WHERE p.operation=NEW.operation AND p.serial=NEW.serial-1",
        "FROM restore_active_owner p JOIN restore_operation_event e ON e.operation=p.operation\n"
        "    WHERE p.operation=NEW.operation AND e.serial=NEW.serial-1 AND e.serial>=p.serial",
        1,
    )
    .replace(
        "WHEN 'start' THEN serial=0",
        "WHEN 'cancel' THEN serial>0 AND phase='cancelled' AND reason IS NULL\n"
        "        WHEN 'cancel-resume' THEN serial>0 AND phase='prepared' AND reason IS NULL\n"
        f"        WHEN 'cancel-pause' {_PAUSED}"
        "'pair-unverified','evidence-unavailable','durability-unverified','space-changed')\n"
        "        WHEN 'start' THEN serial=0",
        1,
    )
    .replace(
        "WHEN 'apply-pause' " + _PAUSED,
        "WHEN 'apply-pause' " + _PAUSED + "'cancel-requested',",
        1,
    )
    .replace(
        "WHEN 'commit-pause' " + _PAUSED,
        "WHEN 'commit-pause' " + _PAUSED + "'cancel-requested',",
        1,
    )
    .replace(
        "WHEN 'complete-pause' " + _PAUSED,
        "WHEN 'complete-pause' " + _PAUSED + "'cancel-requested',",
        1,
    )
    .replace(
        "previous.action NOT IN ('apply-pause','materialize-pause','commit-pause','complete-pause')",
        "previous.action NOT IN ('apply-pause','materialize-pause','commit-pause','complete-pause','cancel-pause')",
        1,
    )
    .replace(
        "OR (previous.phase='prepared' AND NEW.action='apply')",
        "OR (previous.phase='prepared' AND NEW.action IN ('apply','cancel','cancel-pause'))\n"
        "        OR (previous.action='cancel-pause' AND NEW.action='cancel-resume')",
        1,
    )
    .replace(
        "      AND ((NEW.action='complete')=EXISTS(",
        """      AND ((NEW.action='cancel')=EXISTS(
          SELECT 1 FROM restore_cancelled c WHERE c.operation=NEW.operation AND c.serial=NEW.serial))
      AND ((NEW.action='complete')=EXISTS(""",
        1,
    )
    + _CANCELLATION
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
