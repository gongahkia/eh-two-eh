"""Fresh profile for immutable Recovery proposals, pins and confirmation."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_cancelled_schema
from .private_schema import schema_rows

PROFILE = "attached-recovery-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-recovery-v1\n"

_RECOVERY = """
CREATE TABLE restore_recovery_intent(
    operation BLOB NOT NULL REFERENCES restore_prepared(operation),
    paused_serial INTEGER NOT NULL CHECK(paused_serial>0),
    generation INTEGER NOT NULL CHECK(generation>0),
    plan BLOB NOT NULL REFERENCES restore_staged(id),
    digest BLOB NOT NULL UNIQUE CHECK(length(digest)=32),
    observed BLOB NOT NULL CHECK(length(observed)=32),
    safety BLOB NOT NULL CHECK(length(safety)=32),
    observation_digest BLOB NOT NULL CHECK(length(observation_digest)=32),
    observation BLOB NOT NULL CHECK(length(observation)=32),
    stage_state BLOB NOT NULL CHECK(length(stage_state)=32),
    stage_digest BLOB NOT NULL CHECK(length(stage_digest)=32),
    stage_evidence BLOB NOT NULL CHECK(length(stage_evidence)=32),
    nonce BLOB NOT NULL CHECK(length(nonce)=16),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 8388608),
    PRIMARY KEY(operation,paused_serial),
    FOREIGN KEY(operation,paused_serial) REFERENCES restore_operation_event(operation,serial)
) STRICT;
CREATE TABLE restore_recovery_generation(
    operation BLOB NOT NULL REFERENCES restore_prepared(operation),
    generation INTEGER NOT NULL CHECK(generation>0),
    serial INTEGER NOT NULL CHECK(serial>0),
    paused_serial INTEGER NOT NULL CHECK(paused_serial>0 AND serial=paused_serial+1),
    digest BLOB NOT NULL UNIQUE REFERENCES restore_recovery_intent(digest),
    nonce BLOB NOT NULL CHECK(length(nonce)=16),
    confirmation BLOB NOT NULL CHECK(length(confirmation) BETWEEN 1 AND 256),
    PRIMARY KEY(operation,generation),
    UNIQUE(operation,serial),
    FOREIGN KEY(operation,paused_serial) REFERENCES restore_recovery_intent(operation,paused_serial),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;

CREATE VIEW restore_recovery_scope AS
    SELECT p.operation,p.plan,r.working AS safety
    FROM restore_active_owner p JOIN restore_operation o ON o.id=p.operation
    JOIN restore_plan_intent i ON i.id=o.intent
    JOIN restore_staged s ON s.operation=p.operation AND s.id=p.plan
    JOIN restore_retention r ON r.operation=s.operation AND r.key=s.capture_key
    JOIN space w ON w.id=p.space AND w.id=i.space
    WHERE w.cursor=i.source_seq AND w.version=i.expected_version
      AND w.next_seq IS CASE WHEN p.reserved_seq IS NULL THEN i.expected_next
                             WHEN p.reserved_seq=9223372036854775806 THEN NULL
                             ELSE p.reserved_seq+1 END
      AND NOT EXISTS(SELECT 1 FROM restore_materialized m WHERE m.operation=p.operation);

CREATE VIEW restore_recovery_pin AS
    SELECT operation,paused_serial,'recovery-live' AS role,observed AS root FROM restore_recovery_intent
    UNION ALL SELECT operation,paused_serial,'recovery-stage',stage_state FROM restore_recovery_intent
    UNION ALL SELECT operation,paused_serial,'recovery-observation',observation FROM restore_recovery_intent
    UNION ALL SELECT operation,paused_serial,'recovery-stage-evidence',stage_evidence FROM restore_recovery_intent;

CREATE TRIGGER restore_recovery_intent_scope BEFORE INSERT ON restore_recovery_intent
WHEN NOT EXISTS(
    SELECT 1 FROM restore_recovery_scope s JOIN restore_operation_event e USING(operation)
    WHERE s.operation=NEW.operation AND s.plan=NEW.plan AND s.safety=NEW.safety
      AND e.serial=NEW.paused_serial AND e.phase='paused'
      AND e.action IN ('cancel-pause','apply-pause','materialize-pause','recovery-pause')
      AND e.serial=(SELECT max(x.serial) FROM restore_operation_event x WHERE x.operation=s.operation)
      AND NEW.generation=1+coalesce((
          SELECT max(g.generation) FROM restore_recovery_generation g WHERE g.operation=s.operation),0)
)
BEGIN SELECT RAISE(ABORT,'Recovery intent needs the exact paused Space and next generation'); END;
CREATE TRIGGER restore_recovery_generation_scope BEFORE INSERT ON restore_recovery_generation
WHEN NOT EXISTS(
    SELECT 1 FROM restore_recovery_scope s
    JOIN restore_recovery_intent i USING(operation)
    JOIN restore_operation_event e ON e.operation=i.operation AND e.serial=i.paused_serial
    WHERE s.operation=NEW.operation AND s.plan=i.plan AND s.safety=i.safety
      AND i.paused_serial=NEW.paused_serial AND i.generation=NEW.generation
      AND i.digest=NEW.digest AND i.nonce=NEW.nonce
      AND e.phase='paused'
      AND e.serial=(SELECT max(x.serial) FROM restore_operation_event x WHERE x.operation=s.operation)
      AND NEW.generation=1+coalesce((
          SELECT max(g.generation) FROM restore_recovery_generation g WHERE g.operation=s.operation),0)
)
BEGIN SELECT RAISE(ABORT,'Recovery confirmation needs the exact current intent and next generation'); END;
CREATE TRIGGER restore_recovery_intent_no_update BEFORE UPDATE ON restore_recovery_intent
BEGIN SELECT RAISE(ABORT,'immutable Recovery intent'); END;
CREATE TRIGGER restore_recovery_intent_no_delete BEFORE DELETE ON restore_recovery_intent
BEGIN SELECT RAISE(ABORT,'retained Recovery intent'); END;
CREATE TRIGGER restore_recovery_generation_no_update BEFORE UPDATE ON restore_recovery_generation
BEGIN SELECT RAISE(ABORT,'immutable Recovery confirmation'); END;
CREATE TRIGGER restore_recovery_generation_no_delete BEFORE DELETE ON restore_recovery_generation
BEGIN SELECT RAISE(ABORT,'retained Recovery confirmation'); END;
"""

DDL = (
    restore_cancelled_schema.DDL.replace(
        f"'{restore_cancelled_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        "UNION SELECT operation,'materialized-observation',observation FROM restore_materialized;",
        "UNION SELECT operation,'materialized-observation',observation FROM restore_materialized\n"
        "    UNION SELECT operation,role,root FROM restore_recovery_pin;",
        1,
    )
    .replace(
        "WHEN 'start' THEN serial=0",
        "WHEN 'recover' THEN serial>0 AND phase='recovery' AND reason IS NULL\n"
        "        WHEN 'recovery-pause' THEN serial>0 AND phase='paused' AND reason IS 'recovery-requested'\n"
        "        WHEN 'start' THEN serial=0",
        1,
    )
    .replace(
        "previous.action NOT IN ('apply-pause','materialize-pause','commit-pause','complete-pause','cancel-pause')",
        "previous.action NOT IN ('apply-pause','materialize-pause','commit-pause','complete-pause','cancel-pause','recovery-pause')",
        1,
    )
    .replace(
        "OR (previous.action='cancel-pause' AND NEW.action='cancel-resume')",
        """OR (previous.action='cancel-pause' AND NEW.action='cancel-resume')
        OR (previous.action IN ('cancel-pause','apply-pause','materialize-pause','recovery-pause')
            AND (NEW.action='recover' OR
                 (NEW.action='recovery-pause' AND EXISTS(
                  SELECT 1 FROM restore_recovery_intent i
                  WHERE i.operation=previous.operation AND i.paused_serial=previous.serial))))
        OR (previous.action='recover' AND NEW.action='recovery-pause')""",
        1,
    )
    .replace(
        "      AND ((NEW.action='cancel')=EXISTS(",
        """      AND ((NEW.action='recover')=EXISTS(
          SELECT 1 FROM restore_recovery_generation g WHERE g.operation=NEW.operation AND g.serial=NEW.serial))
      AND ((NEW.action='cancel')=EXISTS(""",
        1,
    )
    + _RECOVERY
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
