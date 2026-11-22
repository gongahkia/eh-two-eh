"""Fresh profile for a zero-action Materialized Recovery proof."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_recovery_schema
from .private_schema import schema_rows

PROFILE = "attached-keep-current-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-keep-current-v1\n"

_PROOF = """
CREATE TABLE restore_keep_current(
    operation BLOB PRIMARY KEY REFERENCES restore_prepared(operation),
    generation INTEGER NOT NULL CHECK(generation>0),
    serial INTEGER NOT NULL CHECK(serial>0),
    intent BLOB NOT NULL REFERENCES restore_recovery_generation(digest),
    state BLOB NOT NULL CHECK(length(state)=32),
    retained BLOB NOT NULL CHECK(length(retained)=32),
    observation BLOB NOT NULL CHECK(length(observation)=32),
    digest BLOB NOT NULL UNIQUE CHECK(length(digest)=32),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 8388608),
    FOREIGN KEY(operation,generation) REFERENCES restore_recovery_generation(operation,generation),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE TRIGGER restore_keep_current_scope BEFORE INSERT ON restore_keep_current
WHEN NOT EXISTS(
    SELECT 1 FROM restore_recovery_scope s JOIN restore_recovery_generation g USING(operation)
    JOIN restore_recovery_intent i ON i.operation=g.operation AND i.digest=g.digest
    JOIN restore_operation_event e ON e.operation=g.operation AND e.serial=NEW.serial-1
    WHERE s.operation=NEW.operation AND s.plan=i.plan AND s.safety=i.safety
      AND g.generation=NEW.generation AND g.digest=NEW.intent
      AND i.observed=NEW.state AND i.stage_state=NEW.retained
      AND e.phase='recovery' AND e.serial>=g.serial
      AND e.serial=(SELECT max(x.serial) FROM restore_operation_event x WHERE x.operation=s.operation)
      AND g.generation=(SELECT max(x.generation) FROM restore_recovery_generation x
                       WHERE x.operation=s.operation)
)
BEGIN SELECT RAISE(ABORT,'Keep current needs the exact confirmed Recovery State and active owner'); END;
CREATE TRIGGER restore_keep_current_no_update BEFORE UPDATE ON restore_keep_current
BEGIN SELECT RAISE(ABORT,'immutable Keep current proof'); END;
CREATE TRIGGER restore_keep_current_no_delete BEFORE DELETE ON restore_keep_current
BEGIN SELECT RAISE(ABORT,'retained Keep current proof'); END;
"""

DDL = (
    restore_recovery_schema.DDL.replace(
        f"'{restore_recovery_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        "UNION SELECT operation,role,root FROM restore_recovery_pin;",
        "UNION SELECT operation,role,root FROM restore_recovery_pin\n"
        "    UNION SELECT operation,'keep-current-observation',observation FROM restore_keep_current;",
        1,
    )
    .replace(
        "AND NOT EXISTS(SELECT 1 FROM restore_materialized m WHERE m.operation=p.operation);",
        "AND NOT EXISTS(SELECT 1 FROM restore_materialized m WHERE m.operation=p.operation)\n"
        "      AND NOT EXISTS(SELECT 1 FROM restore_keep_current k WHERE k.operation=p.operation);",
        1,
    )
    .replace(
        "WHEN 'start' THEN serial=0",
        "WHEN 'recovery-materialize' THEN serial>0 AND phase='materialized' AND reason IS NULL\n"
        "        WHEN 'recovery-materialize-resume' THEN serial>0 AND phase='recovery' AND reason IS NULL\n"
        "        WHEN 'recovery-materialize-pause' THEN serial>0 AND phase='paused' AND reason IS NOT NULL "
        "AND reason IN ('target-unverified','retention-unverified','evidence-unavailable',"
        "'durability-unverified','space-changed')\n"
        "        WHEN 'start' THEN serial=0",
        1,
    )
    .replace(
        "('cancel-pause','apply-pause','materialize-pause','recovery-pause')",
        "('cancel-pause','apply-pause','materialize-pause','recovery-pause','recovery-materialize-pause')",
    )
    .replace(
        "'complete-pause','cancel-pause','recovery-pause') AND NEW.action='retry'",
        "'complete-pause','cancel-pause','recovery-pause','recovery-materialize-pause') AND NEW.action='retry'",
        1,
    )
    .replace(
        "OR (previous.action='recover' AND NEW.action='recovery-pause')",
        """OR (previous.phase='recovery'
            AND NEW.action IN ('recovery-pause','recovery-materialize','recovery-materialize-pause'))
        OR (previous.action='recovery-materialize-pause' AND NEW.action='recovery-materialize-resume')""",
        1,
    )
    .replace(
        "(previous.phase='materialized' AND NEW.action IN ('commit','commit-pause'))",
        "(previous.action IN ('materialize','commit-resume') AND NEW.action IN ('commit','commit-pause'))",
        1,
    )
    .replace(
        "      AND ((NEW.action='recover')=EXISTS(",
        """      AND ((NEW.action='recovery-materialize')=EXISTS(
          SELECT 1 FROM restore_keep_current k WHERE k.operation=NEW.operation AND k.serial=NEW.serial))
      AND ((NEW.action='recover')=EXISTS(""",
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
