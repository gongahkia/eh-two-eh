"""Fresh profile for whole-State and retained-original Safety verification."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_safety_moves_schema
from .private_schema import schema_rows

PROFILE = "attached-restore-safety-materialized-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-restore-safety-materialized-v1\n"

_PROOF = """
CREATE TABLE restore_safety_materialized(
    operation BLOB PRIMARY KEY,
    generation INTEGER NOT NULL CHECK(generation>0),
    serial INTEGER NOT NULL CHECK(serial>0),
    intent BLOB NOT NULL REFERENCES restore_safety_stage(intent),
    state BLOB NOT NULL CHECK(length(state)=32),
    retained BLOB NOT NULL CHECK(length(retained)=32),
    observation BLOB NOT NULL CHECK(length(observation)=32),
    digest BLOB NOT NULL UNIQUE CHECK(length(digest)=32),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 8388608),
    first_serial INTEGER NOT NULL CHECK(first_serial>0),
    last_serial INTEGER NOT NULL CHECK(last_serial>=first_serial AND last_serial<serial),
    UNIQUE(operation,generation),
    FOREIGN KEY(operation,generation) REFERENCES restore_safety_ready(operation,generation),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE TABLE restore_safety_materialized_pair(
    operation BLOB NOT NULL,
    generation INTEGER NOT NULL,
    ordinal INTEGER NOT NULL,
    digest BLOB NOT NULL REFERENCES restore_safety_pair(digest),
    PRIMARY KEY(operation,generation,ordinal),
    FOREIGN KEY(operation,generation,ordinal) REFERENCES restore_safety_pair(operation,generation,ordinal),
    FOREIGN KEY(operation,generation) REFERENCES restore_safety_materialized(operation,generation)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE VIEW restore_safety_coverage AS
    SELECT r.operation,r.generation,r.serial AS ready_serial,r.intent,i.safety AS state,
           r.action_count,min(p.serial) AS first_pair,max(p.serial) AS last_pair
    FROM restore_safety_ready r JOIN restore_recovery_intent i ON i.digest=r.intent AND i.mode=1
    LEFT JOIN restore_safety_attempt a USING(operation,generation)
    LEFT JOIN restore_safety_pair p USING(operation,generation)
    WHERE r.generation=(SELECT max(generation) FROM restore_recovery_generation WHERE operation=r.operation)
      AND ((r.action_count=0 AND a.operation IS NULL) OR a.action_count=r.action_count)
    GROUP BY r.operation,r.generation
    HAVING count(p.ordinal)=r.action_count;
CREATE TRIGGER restore_safety_materialized_pair_scope BEFORE INSERT ON restore_safety_materialized_pair
WHEN NOT EXISTS(
    SELECT 1 FROM restore_safety_pair p WHERE p.operation=NEW.operation
      AND p.generation=NEW.generation AND p.ordinal=NEW.ordinal AND p.digest=NEW.digest
)
BEGIN SELECT RAISE(ABORT,'Safety Materialized pair reference requires its exact ordinal and digest'); END;
CREATE TRIGGER restore_safety_materialized_scope BEFORE INSERT ON restore_safety_materialized
WHEN NOT EXISTS(
    SELECT 1 FROM restore_safety_coverage c JOIN restore_recovery_scope p USING(operation)
    JOIN restore_operation_event e ON e.operation=c.operation AND e.serial=NEW.serial-1
    WHERE c.operation=NEW.operation AND c.generation=NEW.generation
      AND c.intent=NEW.intent AND c.state=NEW.state AND e.serial>=coalesce(c.last_pair,c.ready_serial)
      AND NEW.first_serial=coalesce(c.first_pair,e.serial) AND NEW.last_serial=coalesce(c.last_pair,e.serial)
      AND (e.action='recovery-safety-materialize-resume'
           OR (e.action='recovery-safety-ready' AND c.action_count=0 AND e.serial=c.ready_serial)
           OR (e.action='recovery-safety-ack' AND e.serial=c.last_pair))
      AND e.serial=(SELECT max(serial) FROM restore_operation_event WHERE operation=c.operation)
      AND c.action_count=(SELECT count(*) FROM restore_safety_materialized_pair
                          WHERE operation=c.operation AND generation=c.generation)
)
BEGIN SELECT RAISE(ABORT,'Safety Materialized needs the exact confirmed State and all acknowledged pairs'); END;
CREATE TRIGGER restore_safety_materialized_no_update BEFORE UPDATE ON restore_safety_materialized
BEGIN SELECT RAISE(ABORT,'immutable Safety Materialized proof'); END;
CREATE TRIGGER restore_safety_materialized_no_delete BEFORE DELETE ON restore_safety_materialized
BEGIN SELECT RAISE(ABORT,'retained Safety Materialized proof'); END;
CREATE TRIGGER restore_safety_materialized_pair_no_update BEFORE UPDATE ON restore_safety_materialized_pair
BEGIN SELECT RAISE(ABORT,'immutable Safety Materialized pair reference'); END;
CREATE TRIGGER restore_safety_materialized_pair_no_delete BEFORE DELETE ON restore_safety_materialized_pair
BEGIN SELECT RAISE(ABORT,'retained Safety Materialized pair reference'); END;
"""

DDL = (
    restore_safety_moves_schema.DDL.replace(
        f"'{restore_safety_moves_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        "    parent_seq INTEGER NOT NULL CHECK(parent_seq>=0),\n"
        "    reserved_seq INTEGER CHECK(reserved_seq BETWEEN 0 AND 9223372036854775806),",
        "    parent_seq INTEGER NOT NULL CHECK(parent_seq>=0),\n"
        "    reserved_seq INTEGER CHECK(reserved_seq BETWEEN 0 AND 9223372036854775806),\n"
        "    action_count INTEGER NOT NULL CHECK(action_count BETWEEN 0 AND 8192),",
        1,
    )
    .replace(
        "AND r.intent=NEW.intent AND e.action='recovery-safety-ready'",
        "AND r.intent=NEW.intent AND r.action_count=NEW.action_count AND e.action='recovery-safety-ready'",
        1,
    )
    .replace(
        "AND NOT EXISTS(SELECT 1 FROM restore_keep_current k WHERE k.operation=p.operation);",
        "AND NOT EXISTS(SELECT 1 FROM restore_keep_current k WHERE k.operation=p.operation)\n"
        "      AND NOT EXISTS(SELECT 1 FROM restore_safety_materialized m WHERE m.operation=p.operation);",
        1,
    )
    .replace(
        "UNION SELECT operation,'safety-stage-evidence',stage_observation FROM restore_safety_pair;",
        """UNION SELECT operation,'safety-stage-evidence',stage_observation FROM restore_safety_pair
    UNION SELECT operation,'retained',retained FROM restore_safety_materialized
    UNION SELECT operation,'materialized-observation',observation FROM restore_safety_materialized;""",
        1,
    )
    .replace(
        "WHEN 'start' THEN serial=0",
        """WHEN 'recovery-safety-materialize' THEN serial>0 AND phase='materialized' AND reason IS NULL
        WHEN 'recovery-safety-materialize-resume' THEN serial>0 AND phase='recovery' AND reason IS NULL
        WHEN 'recovery-safety-materialize-pause' THEN serial>0 AND phase='paused' AND reason IS NOT NULL
            AND reason IN ('target-unverified','retention-unverified','evidence-unavailable',
                           'durability-unverified','space-changed')
        WHEN 'start' THEN serial=0""",
        1,
    )
    .replace(
        "'recovery-complete-pause') AND NEW.action='retry'",
        "'recovery-complete-pause','recovery-safety-materialize-pause') AND NEW.action='retry'",
        1,
    )
    .replace(
        "OR (previous.phase='recovery'\n",
        """OR (previous.action IN ('recovery-safety-ready','recovery-safety-ack','recovery-safety-materialize-resume')
            AND NEW.action IN ('recovery-safety-materialize','recovery-safety-materialize-pause'))
        OR (previous.action='recovery-safety-materialize-pause' AND NEW.action='recovery-safety-materialize-resume')
        OR (previous.phase='recovery'
""",
        1,
    )
    .replace(
        "      AND ((NEW.action='recovery-safety-ack')=EXISTS(",
        """      AND ((NEW.action='recovery-safety-materialize')=EXISTS(
          SELECT 1 FROM restore_safety_materialized m WHERE m.operation=NEW.operation AND m.serial=NEW.serial))
      AND (NEW.action NOT IN ('recovery-safety-materialize-pause','recovery-safety-materialize-resume')
           OR EXISTS(SELECT 1 FROM restore_safety_coverage c WHERE c.operation=NEW.operation
                     AND previous.serial>=coalesce(c.last_pair,c.ready_serial)))
      AND ((NEW.action='recovery-safety-ack')=EXISTS(""",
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
