"""Fresh profile for terminal restore retention and release of the Space."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_committed_schema
from .private_schema import schema_rows

PROFILE = "attached-completed-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-completed-v1\n"

_RETENTION = """
CREATE TABLE restore_completed(
    operation BLOB PRIMARY KEY REFERENCES restore_committed(operation),
    serial INTEGER NOT NULL CHECK(serial>0),
    committed_serial INTEGER NOT NULL CHECK(committed_serial>0 AND committed_serial<serial),
    generation BLOB NOT NULL CHECK(length(generation) BETWEEN 1 AND 256),
    retained BLOB NOT NULL CHECK(length(retained)=32),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE INDEX restore_prepared_space ON restore_prepared(space);
CREATE VIEW restore_active_owner AS
    SELECT p.* FROM restore_prepared p
    WHERE NOT EXISTS(
        SELECT 1 FROM restore_completed d JOIN restore_operation_event e USING(operation,serial)
        WHERE d.operation=p.operation AND e.action='complete');

-- The proof and checkpoint rows are immutable. Adding the final owner moves
-- their pins under that owner without copying or deleting a reference.
CREATE VIEW restore_operation_root AS
    SELECT operation,'baseline' AS role,baseline AS root FROM restore_retention
    UNION SELECT operation,'target',target FROM restore_retention
    UNION SELECT operation,'working',working FROM restore_retention
    UNION SELECT operation,'pair-state',state FROM restore_applied_pair
    UNION SELECT operation,'pair-observation',observation FROM restore_applied_pair
    UNION SELECT operation,'retained',retained FROM restore_materialized
    UNION SELECT operation,'materialized-observation',observation FROM restore_materialized;
CREATE VIEW restore_completed_pin AS
    SELECT r.operation,r.role,r.root FROM restore_operation_root r
    JOIN restore_completed d USING(operation)
    JOIN restore_operation_event e ON e.operation=d.operation AND e.serial=d.serial
    WHERE e.action='complete';

CREATE TRIGGER restore_completed_scope BEFORE INSERT ON restore_completed
WHEN NOT EXISTS(
    SELECT 1 FROM restore_committed c JOIN restore_commit_context x USING(operation)
    JOIN restore_active_owner p USING(operation)
    JOIN restore_staged s USING(operation) JOIN restore_materialized m USING(operation)
    JOIN space w ON w.id=c.space
    JOIN restore_operation_event e ON e.operation=c.operation AND e.serial=NEW.serial-1
    WHERE c.operation=NEW.operation AND c.serial=NEW.committed_serial
      AND s.generation=NEW.generation AND m.retained=NEW.retained AND p.space=c.space
      AND w.version=c.version AND w.cursor=c.target_seq AND w.next_seq IS x.next_seq
      AND e.phase='committed'
      AND e.serial=(SELECT max(a.serial) FROM restore_operation_event a WHERE a.operation=c.operation)
)
BEGIN SELECT RAISE(ABORT,'Completed needs exact Switched result, retained inventory and active Space'); END;
CREATE TRIGGER restore_completed_no_update BEFORE UPDATE ON restore_completed
BEGIN SELECT RAISE(ABORT,'immutable final retention owner'); END;
CREATE TRIGGER restore_completed_no_delete BEFORE DELETE ON restore_completed
BEGIN SELECT RAISE(ABORT,'retained final retention owner'); END;
CREATE TRIGGER restore_completed_close_retention BEFORE INSERT ON restore_retention
WHEN EXISTS(SELECT 1 FROM restore_completed WHERE operation=NEW.operation)
BEGIN SELECT RAISE(ABORT,'Completed restore retention is closed'); END;
"""

DDL = (
    restore_committed_schema.DDL.replace(
        f"'{restore_committed_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        "    space BLOB NOT NULL UNIQUE REFERENCES space(id),\n    plan BLOB",
        "    space BLOB NOT NULL REFERENCES space(id),\n    plan BLOB",
        1,
    )
    .replace(
        "FROM restore_prepared owner WHERE owner.space=w.id",
        "FROM restore_active_owner owner WHERE owner.space=w.id",
        1,
    )
    .replace(
        "      AND e.phase='pending-preparation' AND s.serial<=e.serial",
        "      AND NOT EXISTS(SELECT 1 FROM restore_active_owner owner WHERE owner.space=w.id)\n"
        "      AND e.phase='pending-preparation' AND s.serial<=e.serial",
        1,
    )
    .replace(
        "FROM restore_prepared WHERE space=NEW.space",
        "FROM restore_active_owner WHERE space=NEW.space",
    )
    .replace(
        "FROM restore_prepared r WHERE r.space=OLD.id AND r.reserved_seq=OLD.next_seq",
        "FROM restore_active_owner r WHERE r.space=OLD.id AND r.reserved_seq=OLD.next_seq",
    )
    .replace(
        "WHEN 'start' THEN serial=0",
        "WHEN 'complete' THEN serial>0 AND phase='completed' AND reason IS NULL\n"
        "        WHEN 'complete-resume' THEN serial>0 AND phase='committed' AND reason IS NULL\n"
        "        WHEN 'complete-pause' THEN serial>0 AND phase='paused' AND reason IS NOT NULL "
        "AND reason IN ('retention-unverified','evidence-unavailable',"
        "'durability-unverified','space-changed')\n"
        "        WHEN 'start' THEN serial=0",
        1,
    )
    .replace(
        "previous.action NOT IN ('apply-pause','materialize-pause','commit-pause')",
        "previous.action NOT IN ('apply-pause','materialize-pause','commit-pause','complete-pause')",
        1,
    )
    .replace(
        "OR (previous.action='commit-pause' AND NEW.action='commit-resume')",
        "OR (previous.action='commit-pause' AND NEW.action='commit-resume')\n"
        "        OR (previous.phase='committed' AND NEW.action IN ('complete','complete-pause'))\n"
        "        OR (previous.action='complete-pause' AND NEW.action='complete-resume')",
        1,
    )
    .replace(
        "      AND ((NEW.action='commit')=EXISTS(",
        """      AND ((NEW.action='complete')=EXISTS(
          SELECT 1 FROM restore_completed d WHERE d.operation=NEW.operation AND d.serial=NEW.serial))
      AND ((NEW.action='commit')=EXISTS(""",
        1,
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
