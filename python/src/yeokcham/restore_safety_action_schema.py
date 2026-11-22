"""Fresh profile for the first live move of a verified Safety generation."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_safety_ready_schema
from .private_schema import schema_rows

PROFILE = "attached-restore-safety-action-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-restore-safety-action-v1\n"

_ACTION = """
CREATE TABLE restore_safety_attempt(
    operation BLOB NOT NULL UNIQUE,
    generation INTEGER NOT NULL CHECK(generation>0),
    ready_serial INTEGER NOT NULL CHECK(ready_serial>0),
    intent BLOB NOT NULL REFERENCES restore_safety_stage(intent),
    action BLOB NOT NULL CHECK(length(action) BETWEEN 1 AND 8388608),
    PRIMARY KEY(operation,generation),
    FOREIGN KEY(operation,generation) REFERENCES restore_safety_ready(operation,generation),
    FOREIGN KEY(operation,ready_serial) REFERENCES restore_operation_event(operation,serial)
) STRICT;
CREATE TRIGGER restore_safety_attempt_scope BEFORE INSERT ON restore_safety_attempt
WHEN NOT EXISTS(
    SELECT 1 FROM restore_safety_ready r JOIN restore_recovery_scope p USING(operation)
    JOIN restore_operation_event e ON e.operation=r.operation AND e.serial=r.serial
    WHERE r.operation=NEW.operation AND r.generation=NEW.generation AND r.serial=NEW.ready_serial
      AND r.intent=NEW.intent AND e.action='recovery-safety-ready'
      AND e.serial=(SELECT max(serial) FROM restore_operation_event WHERE operation=r.operation)
)
BEGIN SELECT RAISE(ABORT,'Safety move needs the exact published generation'); END;
CREATE TRIGGER restore_safety_attempt_no_update BEFORE UPDATE ON restore_safety_attempt
BEGIN SELECT RAISE(ABORT,'immutable Safety move authority'); END;
CREATE TRIGGER restore_safety_attempt_no_delete BEFORE DELETE ON restore_safety_attempt
BEGIN SELECT RAISE(ABORT,'retained Safety move authority'); END;

CREATE TABLE restore_safety_pair(
    operation BLOB NOT NULL,
    generation INTEGER NOT NULL CHECK(generation>0),
    ordinal INTEGER NOT NULL CHECK(ordinal=0),
    serial INTEGER NOT NULL CHECK(serial>0),
    digest BLOB NOT NULL UNIQUE CHECK(length(digest)=32),
    state BLOB NOT NULL CHECK(length(state)=32),
    observation BLOB NOT NULL CHECK(length(observation)=32),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 8388608),
    PRIMARY KEY(operation,generation,ordinal),
    UNIQUE(operation,serial),
    FOREIGN KEY(operation,generation) REFERENCES restore_safety_attempt(operation,generation),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE TRIGGER restore_safety_pair_scope BEFORE INSERT ON restore_safety_pair
WHEN NOT EXISTS(
    SELECT 1 FROM restore_safety_attempt a JOIN restore_recovery_scope p USING(operation)
    JOIN restore_operation_event e ON e.operation=a.operation AND e.serial=NEW.serial-1
    WHERE a.operation=NEW.operation AND a.generation=NEW.generation
      AND e.serial>=a.ready_serial AND e.action IN ('recovery-safety-ready','recovery-safety-resume')
      AND e.serial=(SELECT max(serial) FROM restore_operation_event WHERE operation=a.operation)
)
BEGIN SELECT RAISE(ABORT,'Safety move proof needs the exact action and predecessor'); END;
CREATE TRIGGER restore_safety_pair_no_update BEFORE UPDATE ON restore_safety_pair
BEGIN SELECT RAISE(ABORT,'immutable Safety move proof'); END;
CREATE TRIGGER restore_safety_pair_no_delete BEFORE DELETE ON restore_safety_pair
BEGIN SELECT RAISE(ABORT,'retained Safety move proof'); END;
"""

DDL = (
    restore_safety_ready_schema.DDL.replace(
        f"'{restore_safety_ready_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        "UNION SELECT operation,'safety-stage-evidence',evidence FROM restore_safety_stage;",
        """UNION SELECT operation,'safety-stage-evidence',evidence FROM restore_safety_stage
    UNION SELECT operation,'pair-state',state FROM restore_safety_pair
    UNION SELECT operation,'pair-observation',observation FROM restore_safety_pair;""",
        1,
    )
    .replace(
        "WHEN 'start' THEN serial=0",
        """WHEN 'recovery-safety-ack' THEN serial>0 AND phase='recovery' AND reason IS NULL
        WHEN 'recovery-safety-resume' THEN serial>0 AND phase='recovery' AND reason IS NULL
        WHEN 'recovery-safety-pause' THEN serial>0 AND phase='paused' AND reason IS NOT NULL
            AND reason IN ('pair-unverified','durability-unverified')
        WHEN 'start' THEN serial=0""",
        1,
    )
    .replace(
        "OR (previous.phase='recovery'\n",
        """OR (previous.action IN ('recovery-safety-ready','recovery-safety-resume')
            AND NEW.action IN ('recovery-safety-ack','recovery-safety-pause'))
        OR (previous.action='recovery-safety-pause' AND NEW.action='recovery-safety-resume')
        OR (previous.phase='recovery'
""",
        1,
    )
    .replace(
        "      AND ((NEW.action='recovery-safety-ready')=EXISTS(",
        """      AND (NEW.action!='recovery-pause' OR NOT EXISTS(
          SELECT 1 FROM restore_safety_attempt a WHERE a.operation=NEW.operation))
      AND (NEW.action NOT IN ('recovery-safety-ack','recovery-safety-pause','recovery-safety-resume')
           OR EXISTS(SELECT 1 FROM restore_safety_attempt a WHERE a.operation=NEW.operation
                     AND a.ready_serial<=previous.serial))
      AND ((NEW.action='recovery-safety-ack')=EXISTS(
          SELECT 1 FROM restore_safety_pair x WHERE x.operation=NEW.operation AND x.serial=NEW.serial))
      AND ((NEW.action='recovery-safety-ready')=EXISTS(""",
        1,
    )
    + _ACTION
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
