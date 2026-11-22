"""Fresh profile for staged, explicitly confirmed Restore safety State plans."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_keep_done_schema
from .private_schema import schema_rows

PROFILE = "attached-restore-safety-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-restore-safety-v1\n"

_STAGE = """
CREATE TABLE restore_safety_stage(
    operation BLOB NOT NULL,
    paused_serial INTEGER NOT NULL CHECK(paused_serial>0),
    generation INTEGER NOT NULL CHECK(generation>0),
    intent BLOB NOT NULL UNIQUE REFERENCES restore_recovery_intent(digest),
    native BLOB NOT NULL CHECK(length(native) BETWEEN 1 AND 256),
    state BLOB NOT NULL CHECK(length(state)=32),
    evidence BLOB NOT NULL CHECK(length(evidence)=32),
    evidence_digest BLOB NOT NULL CHECK(length(evidence_digest)=32),
    PRIMARY KEY(operation,paused_serial),
    FOREIGN KEY(operation,paused_serial) REFERENCES restore_recovery_intent(operation,paused_serial)
) STRICT;
CREATE TRIGGER restore_safety_stage_scope BEFORE INSERT ON restore_safety_stage
WHEN NOT EXISTS(
    SELECT 1 FROM restore_recovery_intent i
    WHERE i.operation=NEW.operation AND i.paused_serial=NEW.paused_serial
      AND i.generation=NEW.generation AND i.mode=1 AND i.digest=NEW.intent
      AND NEW.native!=(SELECT generation FROM restore_staged s WHERE s.operation=i.operation)
)
BEGIN SELECT RAISE(ABORT,'Safety stage needs its exact Restore safety State intent'); END;
CREATE TRIGGER restore_safety_stage_no_update BEFORE UPDATE ON restore_safety_stage
BEGIN SELECT RAISE(ABORT,'immutable Restore safety State stage'); END;
CREATE TRIGGER restore_safety_stage_no_delete BEFORE DELETE ON restore_safety_stage
BEGIN SELECT RAISE(ABORT,'retained Restore safety State stage'); END;
"""

DDL = (
    restore_keep_done_schema.DDL.replace(
        f"'{restore_keep_done_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        "    PRIMARY KEY(operation,paused_serial),\n"
        "    FOREIGN KEY(operation,paused_serial) REFERENCES restore_operation_event(operation,serial)",
        "    mode INTEGER NOT NULL DEFAULT 0 CHECK(mode IN (0,1)),\n"
        "    safety_stage BLOB REFERENCES restore_safety_stage(intent) DEFERRABLE INITIALLY DEFERRED,\n"
        "    CHECK((mode=0 AND safety_stage IS NULL) OR (mode=1 AND safety_stage IS digest)),\n"
        "    PRIMARY KEY(operation,paused_serial),\n"
        "    FOREIGN KEY(operation,paused_serial) REFERENCES restore_operation_event(operation,serial)",
        1,
    )
    .replace(
        "AND i.digest=NEW.digest AND i.nonce=NEW.nonce",
        "AND i.digest=NEW.digest AND i.nonce=NEW.nonce\n"
        "      AND (i.mode=0 OR EXISTS(SELECT 1 FROM restore_safety_stage s WHERE s.intent=i.digest))",
        1,
    )
    .replace(
        "AND i.observed=NEW.state AND i.stage_state=NEW.retained",
        "AND i.mode=0 AND i.observed=NEW.state AND i.stage_state=NEW.retained",
        1,
    )
    .replace(
        "UNION SELECT operation,'keep-done-evidence',evidence FROM restore_keep_completed;",
        "UNION SELECT operation,'keep-done-evidence',evidence FROM restore_keep_completed\n"
        "    UNION SELECT operation,'safety-stage',state FROM restore_safety_stage\n"
        "    UNION SELECT operation,'safety-stage-evidence',evidence FROM restore_safety_stage;",
        1,
    )
    .replace(
        "WHEN 'start' THEN serial=0",
        "WHEN 'recover-safety' THEN serial>0 AND phase='recovery' AND reason IS NULL\n"
        "        WHEN 'start' THEN serial=0",
        1,
    )
    .replace(
        "AND (NEW.action='recover' OR",
        "AND (NEW.action IN ('recover','recover-safety') OR",
        1,
    )
    .replace(
        """AND ((NEW.action='recover')=EXISTS(
          SELECT 1 FROM restore_recovery_generation g WHERE g.operation=NEW.operation AND g.serial=NEW.serial))""",
        """AND ((NEW.action IN ('recover','recover-safety'))=EXISTS(
          SELECT 1 FROM restore_recovery_generation g WHERE g.operation=NEW.operation AND g.serial=NEW.serial))
      AND (NEW.action NOT IN ('recover','recover-safety') OR EXISTS(
          SELECT 1 FROM restore_recovery_generation g JOIN restore_recovery_intent i ON i.digest=g.digest
          WHERE g.operation=NEW.operation AND g.serial=NEW.serial
            AND i.mode=CASE NEW.action WHEN 'recover' THEN 0 ELSE 1 END))
      AND (NEW.action NOT IN ('recovery-materialize','recovery-materialize-pause','recovery-materialize-resume')
           OR (SELECT i.mode FROM restore_recovery_generation g JOIN restore_recovery_intent i ON i.digest=g.digest
               WHERE g.operation=NEW.operation ORDER BY g.generation DESC LIMIT 1) IS 0)""",
        1,
    )
    + _STAGE
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
