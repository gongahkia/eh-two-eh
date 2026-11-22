"""Fresh profile for numbered Safety stage publication and Save reservations."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_safety_schema
from .private_schema import schema_rows

PROFILE = "attached-restore-safety-ready-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-restore-safety-ready-v1\n"

_READY = """
CREATE TABLE restore_safety_ready(
    operation BLOB NOT NULL,
    generation INTEGER NOT NULL CHECK(generation>0),
    serial INTEGER NOT NULL CHECK(serial>0),
    intent BLOB NOT NULL UNIQUE REFERENCES restore_safety_stage(intent),
    native BLOB NOT NULL CHECK(length(native) BETWEEN 1 AND 256),
    stage_digest BLOB NOT NULL CHECK(length(stage_digest)=32),
    observed BLOB NOT NULL CHECK(length(observed)=32),
    parent_seq INTEGER NOT NULL CHECK(parent_seq>=0),
    reserved_seq INTEGER CHECK(reserved_seq BETWEEN 0 AND 9223372036854775806),
    PRIMARY KEY(operation,generation),
    UNIQUE(operation,serial),
    UNIQUE(operation,reserved_seq),
    FOREIGN KEY(operation,generation) REFERENCES restore_recovery_generation(operation,generation),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE VIEW restore_safety_allocator AS
    SELECT p.operation, CASE
        WHEN a.reserved_seq=9223372036854775806 THEN NULL
        WHEN a.reserved_seq IS NOT NULL THEN a.reserved_seq+1
        WHEN p.reserved_seq IS NULL THEN i.expected_next
        WHEN p.reserved_seq=9223372036854775806 THEN NULL
        ELSE p.reserved_seq+1 END AS next_seq
    FROM restore_prepared p JOIN restore_operation o ON o.id=p.operation
    JOIN restore_plan_intent i ON i.id=o.intent
    LEFT JOIN (SELECT operation,max(reserved_seq) AS reserved_seq FROM restore_safety_ready
               GROUP BY operation) a ON a.operation=p.operation;
CREATE TRIGGER restore_safety_ready_scope BEFORE INSERT ON restore_safety_ready
WHEN NOT EXISTS(
    SELECT 1 FROM restore_recovery_scope p JOIN restore_recovery_generation g USING(operation)
    JOIN restore_recovery_intent i ON i.digest=g.digest AND i.mode=1
    JOIN restore_safety_stage s ON s.intent=i.digest
    JOIN restore_operation_event e ON e.operation=g.operation AND e.serial=g.serial
    JOIN restore_operation o ON o.id=g.operation
    JOIN restore_plan_intent b ON b.id=o.intent
    JOIN space w ON w.id=b.space
    WHERE g.operation=NEW.operation AND g.generation=NEW.generation AND g.digest=NEW.intent
      AND g.serial=NEW.serial-1 AND e.action='recover-safety'
      AND e.serial=(SELECT max(serial) FROM restore_operation_event WHERE operation=g.operation)
      AND s.native=NEW.native AND s.evidence_digest=NEW.stage_digest
      AND i.observed=NEW.observed AND b.source_seq=NEW.parent_seq
      AND w.version<9223372036854775807
      AND (
           (i.observed IN (b.source_state,p.safety) AND NEW.reserved_seq IS NULL)
           OR (i.observed NOT IN (b.source_state,p.safety) AND w.next_seq IS NOT NULL
               AND NEW.reserved_seq=w.next_seq)
      )
)
BEGIN SELECT RAISE(ABORT,'Safety stage publication needs its exact confirmed plan and reservation'); END;
CREATE TRIGGER restore_safety_ready_reserve AFTER INSERT ON restore_safety_ready
WHEN NEW.reserved_seq IS NOT NULL
BEGIN
    UPDATE space SET next_seq=CASE NEW.reserved_seq WHEN 9223372036854775806 THEN NULL
                                                   ELSE NEW.reserved_seq+1 END
    WHERE id=(SELECT space FROM restore_active_owner WHERE operation=NEW.operation);
END;
CREATE TRIGGER restore_safety_ready_no_update BEFORE UPDATE ON restore_safety_ready
BEGIN SELECT RAISE(ABORT,'immutable Safety stage publication'); END;
CREATE TRIGGER restore_safety_ready_no_delete BEFORE DELETE ON restore_safety_ready
BEGIN SELECT RAISE(ABORT,'retained Safety stage publication'); END;
"""

DDL = (
    restore_safety_schema.DDL.replace(
        f"'{restore_safety_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        """AND w.next_seq IS CASE WHEN p.reserved_seq IS NULL THEN i.expected_next
                             WHEN p.reserved_seq=9223372036854775806 THEN NULL
                             ELSE p.reserved_seq+1 END
      AND NOT EXISTS(SELECT 1 FROM restore_materialized m WHERE m.operation=p.operation)
      AND NOT EXISTS(SELECT 1 FROM restore_keep_current k WHERE k.operation=p.operation);""",
        """AND w.next_seq IS (SELECT next_seq FROM restore_safety_allocator a WHERE a.operation=p.operation)
      AND NOT EXISTS(SELECT 1 FROM restore_materialized m WHERE m.operation=p.operation)
      AND NOT EXISTS(SELECT 1 FROM restore_keep_current k WHERE k.operation=p.operation);""",
        1,
    )
    .replace(
        """CASE WHEN p.reserved_seq IS NULL THEN i.expected_next
                WHEN p.reserved_seq=9223372036854775806 THEN NULL
                ELSE p.reserved_seq+1 END AS prepared_next""",
        "(SELECT next_seq FROM restore_safety_allocator a WHERE a.operation=p.operation) AS prepared_next",
        1,
    )
    .replace(
        "AND c.expected_version=OLD.version AND c.source_seq=OLD.cursor)))",
        """AND c.expected_version=OLD.version AND c.source_seq=OLD.cursor)
            OR EXISTS(SELECT 1 FROM restore_safety_ready r
                      JOIN restore_active_owner p USING(operation)
                      JOIN restore_operation_event e ON e.operation=r.operation AND e.serial=r.serial-1
                      WHERE p.space=OLD.id AND r.reserved_seq=OLD.next_seq AND r.parent_seq=OLD.cursor
                        AND e.action='recover-safety'
                        AND e.serial=(SELECT max(serial) FROM restore_operation_event WHERE operation=r.operation))))""",
        1,
    )
    .replace(
        "WHEN 'start' THEN serial=0",
        "WHEN 'recovery-safety-ready' THEN serial>0 AND phase='recovery' AND reason IS NULL\n"
        "        WHEN 'start' THEN serial=0",
        1,
    )
    .replace(
        "OR (previous.phase='recovery'\n",
        "OR (previous.action='recover-safety' AND NEW.action='recovery-safety-ready')\n"
        "        OR (previous.phase='recovery'\n",
        1,
    )
    .replace(
        "      AND ((NEW.action IN ('recover','recover-safety'))=EXISTS(",
        """      AND ((NEW.action='recovery-safety-ready')=EXISTS(
          SELECT 1 FROM restore_safety_ready r WHERE r.operation=NEW.operation AND r.serial=NEW.serial))
      AND ((NEW.action IN ('recover','recover-safety'))=EXISTS(""",
        1,
    )
    + _READY
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
