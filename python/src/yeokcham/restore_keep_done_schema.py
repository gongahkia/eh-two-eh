"""Fresh profile for terminal Keep current retention and Space release."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_keep_switched_schema
from .private_schema import schema_rows

PROFILE = "attached-keep-done-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-keep-done-v1\n"

_RETENTION = """
CREATE TABLE restore_keep_completed(
    operation BLOB PRIMARY KEY REFERENCES restore_keep_committed(operation),
    generation INTEGER NOT NULL CHECK(generation>0),
    serial INTEGER NOT NULL CHECK(serial>0),
    committed_serial INTEGER NOT NULL CHECK(committed_serial>0 AND committed_serial<serial),
    stage BLOB NOT NULL CHECK(length(stage) BETWEEN 1 AND 256),
    retained BLOB NOT NULL CHECK(length(retained)=32),
    prior_digest BLOB NOT NULL CHECK(length(prior_digest)=32),
    evidence BLOB NOT NULL CHECK(length(evidence)=32),
    evidence_digest BLOB NOT NULL CHECK(length(evidence_digest)=32),
    FOREIGN KEY(operation,generation) REFERENCES restore_recovery_generation(operation,generation),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE TRIGGER restore_keep_completed_scope BEFORE INSERT ON restore_keep_completed
WHEN NOT EXISTS(
    SELECT 1 FROM restore_keep_committed c JOIN restore_keep_commit_context x USING(operation)
    JOIN restore_keep_current k USING(operation)
    JOIN restore_recovery_intent i ON i.operation=k.operation AND i.digest=k.intent
    JOIN restore_active_owner p ON p.operation=c.operation AND p.space=c.space
    JOIN restore_staged s ON s.operation=p.operation AND s.id=p.plan
    JOIN space w ON w.id=c.space
    JOIN restore_operation_event e ON e.operation=c.operation AND e.serial=NEW.serial-1
    WHERE c.operation=NEW.operation AND c.serial=NEW.committed_serial
      AND c.generation=NEW.generation AND k.generation=c.generation AND i.generation=c.generation
      AND s.generation=NEW.stage AND k.retained=NEW.retained
      AND i.stage_state=NEW.retained AND i.stage_digest=NEW.prior_digest
      AND w.version=c.version AND w.cursor=c.target_seq
      AND w.next_seq IS CASE WHEN c.recovery_seq IS NULL THEN x.prepared_next
                             WHEN c.recovery_seq=9223372036854775806 THEN NULL
                             ELSE c.recovery_seq+1 END
      AND e.action IN ('recovery-commit','recovery-complete-resume')
      AND e.serial=(SELECT max(a.serial) FROM restore_operation_event a WHERE a.operation=c.operation)
)
BEGIN SELECT RAISE(ABORT,'Keep current Done needs the exact Switched generation, retained inventory and Space'); END;
CREATE TRIGGER restore_keep_completed_no_update BEFORE UPDATE ON restore_keep_completed
BEGIN SELECT RAISE(ABORT,'immutable Keep current final retention'); END;
CREATE TRIGGER restore_keep_completed_no_delete BEFORE DELETE ON restore_keep_completed
BEGIN SELECT RAISE(ABORT,'retained Keep current final ownership'); END;
CREATE TRIGGER restore_keep_completed_close_retention BEFORE INSERT ON restore_retention
WHEN EXISTS(SELECT 1 FROM restore_keep_completed WHERE operation=NEW.operation)
BEGIN SELECT RAISE(ABORT,'Completed restore retention is closed'); END;
"""

DDL = (
    restore_keep_switched_schema.DDL.replace(
        f"'{restore_keep_switched_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        "WHERE c.operation=p.operation AND e.action='cancel');",
        "WHERE c.operation=p.operation AND e.action='cancel')\n"
        "      AND NOT EXISTS(SELECT 1 FROM restore_keep_completed d\n"
        "          JOIN restore_operation_event e USING(operation,serial)\n"
        "          WHERE d.operation=p.operation AND e.action='recovery-complete');",
        1,
    )
    .replace(
        "UNION SELECT operation,'keep-current-observation',observation FROM restore_keep_current;",
        "UNION SELECT operation,'keep-current-observation',observation FROM restore_keep_current\n"
        "    UNION SELECT operation,'keep-done-evidence',evidence FROM restore_keep_completed;",
        1,
    )
    .replace(
        "WHERE e.action='complete';",
        """WHERE e.action='complete'
    UNION ALL
    SELECT r.operation,r.role,r.root FROM restore_operation_root r
    JOIN restore_keep_completed d USING(operation)
    JOIN restore_operation_event e ON e.operation=d.operation AND e.serial=d.serial
    WHERE e.action='recovery-complete';""",
        1,
    )
    .replace(
        "WHEN 'start' THEN serial=0",
        "WHEN 'recovery-complete' THEN serial>0 AND phase='completed' AND reason IS NULL\n"
        "        WHEN 'recovery-complete-resume' THEN serial>0 AND phase='committed' AND reason IS NULL\n"
        "        WHEN 'recovery-complete-pause' THEN serial>0 AND phase='paused' AND reason IS NOT NULL "
        "AND reason IN ('retention-unverified','evidence-unavailable','durability-unverified','space-changed')\n"
        "        WHEN 'start' THEN serial=0",
        1,
    )
    .replace(
        "'recovery-commit-pause') AND NEW.action='retry'",
        "'recovery-commit-pause','recovery-complete-pause') AND NEW.action='retry'",
        1,
    )
    .replace(
        "OR (previous.action='recovery-commit-pause' AND NEW.action='recovery-commit-resume')",
        """OR (previous.action='recovery-commit-pause' AND NEW.action='recovery-commit-resume')
        OR (previous.action IN ('recovery-commit','recovery-complete-resume')
            AND NEW.action IN ('recovery-complete','recovery-complete-pause'))
        OR (previous.action='recovery-complete-pause' AND NEW.action='recovery-complete-resume')""",
        1,
    )
    .replace(
        "      AND ((NEW.action='recovery-commit')=EXISTS(",
        """      AND ((NEW.action='recovery-complete')=EXISTS(
          SELECT 1 FROM restore_keep_completed d WHERE d.operation=NEW.operation AND d.serial=NEW.serial))
      AND ((NEW.action='recovery-commit')=EXISTS(""",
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
