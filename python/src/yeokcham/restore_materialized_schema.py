"""Fresh profile for whole-target and retained-original proof ownership."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_applying_schema
from .private_schema import schema_rows

PROFILE = "attached-materialized-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-materialized-v1\n"

_PROOF = """
CREATE TABLE restore_materialized(
    operation BLOB PRIMARY KEY REFERENCES restore_applying(operation),
    serial INTEGER NOT NULL CHECK(serial>0),
    plan BLOB NOT NULL REFERENCES restore_staged(id),
    state BLOB NOT NULL CHECK(length(state)=32),
    retained BLOB NOT NULL CHECK(length(retained)=32),
    observation BLOB NOT NULL CHECK(length(observation)=32),
    digest BLOB NOT NULL UNIQUE CHECK(length(digest)=32),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 8388608),
    first_serial INTEGER NOT NULL CHECK(first_serial>0),
    last_serial INTEGER NOT NULL CHECK(last_serial BETWEEN first_serial AND serial-1),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE TABLE restore_materialized_pair(
    operation BLOB NOT NULL REFERENCES restore_materialized(operation)
        DEFERRABLE INITIALLY DEFERRED,
    ordinal INTEGER NOT NULL,
    digest BLOB NOT NULL REFERENCES restore_applied_pair(digest),
    PRIMARY KEY(operation,ordinal),
    FOREIGN KEY(operation,ordinal) REFERENCES restore_applied_pair(operation,ordinal)
) STRICT;
CREATE TRIGGER restore_materialized_pair_scope BEFORE INSERT ON restore_materialized_pair
WHEN EXISTS(SELECT 1 FROM restore_materialized WHERE operation=NEW.operation)
 OR NOT EXISTS(SELECT 1 FROM restore_applied_pair p
    WHERE p.operation=NEW.operation AND p.ordinal=NEW.ordinal AND p.digest=NEW.digest)
BEGIN SELECT RAISE(ABORT,'Materialized pair needs its exact acknowledged ordinal'); END;
CREATE TRIGGER restore_materialized_scope BEFORE INSERT ON restore_materialized
WHEN NOT EXISTS(
    SELECT 1 FROM restore_applying a JOIN restore_prepared p USING(operation)
    JOIN restore_operation o ON o.id=a.operation
    JOIN restore_plan_intent i ON i.id=o.intent
    JOIN space w ON w.id=i.space
    JOIN restore_operation_event e ON e.operation=a.operation AND e.serial=NEW.serial-1
    WHERE a.operation=NEW.operation AND p.plan=NEW.plan AND i.target_state=NEW.state
      AND e.phase='applying'
      AND e.serial=(SELECT max(x.serial) FROM restore_operation_event x WHERE x.operation=a.operation)
      AND w.version=i.expected_version AND w.cursor=i.source_seq
      AND w.next_seq IS CASE WHEN p.reserved_seq IS NULL THEN i.expected_next
                             WHEN p.reserved_seq=9223372036854775806 THEN NULL
                             ELSE p.reserved_seq+1 END
      AND a.actions=(SELECT count(*) FROM restore_applied_pair b WHERE b.operation=a.operation)
      AND a.actions=(SELECT count(*) FROM restore_materialized_pair b WHERE b.operation=a.operation)
      AND NEW.first_serial=coalesce((SELECT min(b.serial) FROM restore_applied_pair b
                                    WHERE b.operation=a.operation),e.serial)
      AND NEW.last_serial=coalesce((SELECT max(b.serial) FROM restore_applied_pair b
                                   WHERE b.operation=a.operation),e.serial)
)
BEGIN SELECT RAISE(ABORT,'Materialized needs its exact owner, target, serial and pair coverage'); END;
CREATE TRIGGER restore_materialized_no_update BEFORE UPDATE ON restore_materialized
BEGIN SELECT RAISE(ABORT,'immutable Materialized proof'); END;
CREATE TRIGGER restore_materialized_no_delete BEFORE DELETE ON restore_materialized
BEGIN SELECT RAISE(ABORT,'retained Materialized proof'); END;
CREATE TRIGGER restore_materialized_pair_no_update BEFORE UPDATE ON restore_materialized_pair
BEGIN SELECT RAISE(ABORT,'immutable Materialized pair'); END;
CREATE TRIGGER restore_materialized_pair_no_delete BEFORE DELETE ON restore_materialized_pair
BEGIN SELECT RAISE(ABORT,'retained Materialized pair'); END;
"""

DDL = (
    restore_applying_schema.DDL.replace(
        f"'{restore_applying_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        "WHEN 'start' THEN serial=0",
        "WHEN 'materialize' THEN serial>0 AND phase='materialized' AND reason IS NULL\n"
        "        WHEN 'materialize-resume' THEN serial>0 AND phase='applying' AND reason IS NULL\n"
        "        WHEN 'materialize-pause' THEN serial>0 AND phase='paused' AND reason IS NOT NULL "
        "AND reason IN ('target-unverified','retention-unverified','evidence-unavailable',"
        "'durability-unverified','space-changed')\n"
        "        WHEN 'start' THEN serial=0",
        1,
    )
    .replace(
        "previous.action!='apply-pause'",
        "previous.action NOT IN ('apply-pause','materialize-pause')",
        1,
    )
    .replace(
        "NEW.action IN ('apply-ack','apply-pause')",
        "NEW.action IN ('apply-ack','apply-pause','materialize','materialize-pause')",
        1,
    )
    .replace(
        "OR (previous.action='apply-pause' AND NEW.action='apply-resume')",
        "OR (previous.action='apply-pause' AND NEW.action='apply-resume')\n"
        "        OR (previous.action='materialize-pause' AND NEW.action='materialize-resume')",
        1,
    )
    .replace(
        "      AND ((NEW.action='apply-ack')=EXISTS(",
        """      AND ((NEW.action='materialize')=EXISTS(
          SELECT 1 FROM restore_materialized m WHERE m.operation=NEW.operation AND m.serial=NEW.serial))
      AND (NEW.action NOT IN ('materialize-pause','materialize-resume') OR EXISTS(
          SELECT 1 FROM restore_applying a WHERE a.operation=NEW.operation
            AND a.actions=(SELECT count(*) FROM restore_applied_pair p WHERE p.operation=a.operation)))
      AND ((NEW.action='apply-ack')=EXISTS(""",
        1,
    )
    + _PROOF
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
