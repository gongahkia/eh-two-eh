"""Fresh profile for terminal Safety retention and Space release."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_safety_switched_schema
from .private_schema import schema_rows

PROFILE = "attached-restore-safety-done-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-restore-safety-done-v1\n"

_RETENTION = """
CREATE TABLE restore_safety_completed(
    operation BLOB PRIMARY KEY REFERENCES restore_safety_committed(operation),
    generation INTEGER NOT NULL CHECK(generation>0),
    serial INTEGER NOT NULL CHECK(serial>0),
    committed_serial INTEGER NOT NULL CHECK(committed_serial>0 AND committed_serial<serial),
    numbered_stage BLOB NOT NULL CHECK(length(numbered_stage) BETWEEN 1 AND 256),
    numbered_retained BLOB NOT NULL CHECK(length(numbered_retained)=32),
    numbered_prior BLOB NOT NULL CHECK(length(numbered_prior)=32),
    earlier_stage BLOB NOT NULL CHECK(length(earlier_stage) BETWEEN 1 AND 256),
    earlier_retained BLOB NOT NULL CHECK(length(earlier_retained)=32),
    earlier_prior BLOB NOT NULL CHECK(length(earlier_prior)=32),
    numbered_evidence BLOB NOT NULL CHECK(length(numbered_evidence)=32),
    numbered_digest BLOB NOT NULL CHECK(length(numbered_digest)=32),
    earlier_evidence BLOB NOT NULL CHECK(length(earlier_evidence)=32),
    earlier_digest BLOB NOT NULL CHECK(length(earlier_digest)=32),
    FOREIGN KEY(operation,generation) REFERENCES restore_safety_ready(operation,generation),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE TRIGGER restore_safety_completed_scope BEFORE INSERT ON restore_safety_completed
WHEN NOT EXISTS(
    SELECT 1 FROM restore_safety_committed c JOIN restore_safety_commit_context x USING(operation)
    JOIN restore_safety_materialized m ON m.operation=c.operation AND m.generation=c.generation
    JOIN restore_safety_ready r ON r.operation=m.operation AND r.generation=m.generation AND r.intent=m.intent
    JOIN restore_recovery_intent i ON i.digest=r.intent AND i.mode=1
    JOIN restore_active_owner p ON p.operation=c.operation AND p.space=c.space
    JOIN restore_staged s ON s.operation=p.operation AND s.id=p.plan
    JOIN space w ON w.id=c.space
    JOIN restore_operation_event e ON e.operation=c.operation AND e.serial=NEW.serial-1
    WHERE c.operation=NEW.operation AND c.generation=NEW.generation AND c.serial=NEW.committed_serial
      AND r.native=NEW.numbered_stage AND m.retained=NEW.numbered_retained
      AND NEW.numbered_prior=coalesce(
          (SELECT stage_digest FROM restore_safety_pair q
           WHERE q.operation=c.operation AND q.generation=c.generation ORDER BY ordinal DESC LIMIT 1),
          r.stage_digest)
      AND s.generation=NEW.earlier_stage AND i.stage_state=NEW.earlier_retained
      AND i.stage_digest=NEW.earlier_prior
      AND w.version=c.version AND w.cursor=c.target_seq AND w.next_seq IS x.next_seq
      AND (e.action='recovery-safety-complete-resume'
           OR (e.action='recovery-safety-commit' AND e.serial=c.serial))
      AND e.serial=(SELECT max(serial) FROM restore_operation_event WHERE operation=c.operation)
)
BEGIN SELECT RAISE(ABORT,'Safety Done needs the exact Switched generation, both retained stages and Space'); END;
CREATE TRIGGER restore_safety_completed_no_update BEFORE UPDATE ON restore_safety_completed
BEGIN SELECT RAISE(ABORT,'immutable Safety final retention'); END;
CREATE TRIGGER restore_safety_completed_no_delete BEFORE DELETE ON restore_safety_completed
BEGIN SELECT RAISE(ABORT,'retained Safety final ownership'); END;
CREATE TRIGGER restore_safety_completed_close_retention BEFORE INSERT ON restore_retention
WHEN EXISTS(SELECT 1 FROM restore_safety_completed WHERE operation=NEW.operation)
BEGIN SELECT RAISE(ABORT,'Completed restore retention is closed'); END;
"""

DDL = (
    restore_safety_switched_schema.DDL.replace(
        f"'{restore_safety_switched_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        "WHERE d.operation=p.operation AND e.action='recovery-complete');",
        """WHERE d.operation=p.operation AND e.action='recovery-complete')
      AND NOT EXISTS(SELECT 1 FROM restore_safety_completed d
          JOIN restore_operation_event e USING(operation,serial)
          WHERE d.operation=p.operation AND e.action='recovery-safety-complete');""",
        1,
    )
    .replace(
        "UNION SELECT operation,'materialized-observation',observation FROM restore_safety_materialized;",
        """UNION SELECT operation,'materialized-observation',observation FROM restore_safety_materialized
    UNION SELECT operation,'safety-done-numbered-evidence',numbered_evidence FROM restore_safety_completed
    UNION SELECT operation,'safety-done-earlier-evidence',earlier_evidence FROM restore_safety_completed;""",
        1,
    )
    .replace(
        "WHERE e.action='recovery-complete';",
        """WHERE e.action='recovery-complete'
    UNION ALL
    SELECT r.operation,r.role,r.root FROM restore_operation_root r
    JOIN restore_safety_completed d USING(operation)
    JOIN restore_operation_event e ON e.operation=d.operation AND e.serial=d.serial
    WHERE e.action='recovery-safety-complete';""",
        1,
    )
    .replace(
        "WHEN 'start' THEN serial=0",
        """WHEN 'recovery-safety-complete' THEN serial>0 AND phase='completed' AND reason IS NULL
        WHEN 'recovery-safety-complete-resume' THEN serial>0 AND phase='committed' AND reason IS NULL
        WHEN 'recovery-safety-complete-pause' THEN serial>0 AND phase='paused' AND reason IS NOT NULL
            AND reason IN ('retention-unverified','evidence-unavailable','durability-unverified','space-changed')
        WHEN 'start' THEN serial=0""",
        1,
    )
    .replace(
        "'recovery-safety-commit-pause') AND NEW.action='retry'",
        "'recovery-safety-commit-pause','recovery-safety-complete-pause') AND NEW.action='retry'",
        1,
    )
    .replace(
        "OR (previous.action='recovery-safety-commit-pause' AND NEW.action='recovery-safety-commit-resume')",
        """OR (previous.action='recovery-safety-commit-pause' AND NEW.action='recovery-safety-commit-resume')
        OR (previous.action IN ('recovery-safety-commit','recovery-safety-complete-resume')
            AND NEW.action IN ('recovery-safety-complete','recovery-safety-complete-pause'))
        OR (previous.action='recovery-safety-complete-pause' AND NEW.action='recovery-safety-complete-resume')""",
        1,
    )
    .replace(
        "      AND ((NEW.action='recovery-safety-commit')=EXISTS(",
        """      AND ((NEW.action='recovery-safety-complete')=EXISTS(
          SELECT 1 FROM restore_safety_completed d WHERE d.operation=NEW.operation AND d.serial=NEW.serial))
      AND (NEW.action NOT IN ('recovery-safety-complete-pause','recovery-safety-complete-resume')
           OR EXISTS(SELECT 1 FROM restore_safety_committed c WHERE c.operation=NEW.operation
                     AND c.serial<=previous.serial))
      AND ((NEW.action='recovery-safety-commit')=EXISTS(""",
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
