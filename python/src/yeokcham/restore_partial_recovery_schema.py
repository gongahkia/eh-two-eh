"""Fresh attached profile for replanning a partially applied Safety restore."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_safety_done_schema
from .private_schema import schema_rows

PROFILE = "attached-restore-partial-recovery-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-restore-partial-recovery-v1\n"

_NUMBERED = """
CREATE TABLE restore_recovery_numbered(
    operation BLOB NOT NULL,
    paused_serial INTEGER NOT NULL CHECK(paused_serial>0),
    generation INTEGER NOT NULL CHECK(generation>0),
    native BLOB NOT NULL CHECK(length(native) BETWEEN 1 AND 256),
    state BLOB NOT NULL CHECK(length(state)=32),
    evidence BLOB NOT NULL CHECK(length(evidence)=32),
    digest BLOB NOT NULL CHECK(length(digest)=32),
    PRIMARY KEY(operation,paused_serial,generation),
    FOREIGN KEY(operation,paused_serial) REFERENCES restore_recovery_intent(operation,paused_serial),
    FOREIGN KEY(operation,generation) REFERENCES restore_safety_ready(operation,generation)
) STRICT;
CREATE TRIGGER restore_recovery_numbered_scope BEFORE INSERT ON restore_recovery_numbered
WHEN NOT EXISTS(
    SELECT 1 FROM restore_recovery_intent i JOIN restore_safety_ready r USING(operation)
    JOIN restore_recovery_scope s USING(operation)
    WHERE i.operation=NEW.operation AND i.paused_serial=NEW.paused_serial
      AND r.generation=NEW.generation AND r.generation<i.generation AND r.native=NEW.native
      AND r.serial<i.paused_serial
      AND i.paused_serial=(SELECT max(serial) FROM restore_operation_event
                          WHERE operation=i.operation)
)
BEGIN SELECT RAISE(ABORT,'numbered retention needs its exact paused proposal and earlier stage'); END;
CREATE TRIGGER restore_recovery_numbered_no_update BEFORE UPDATE ON restore_recovery_numbered
BEGIN SELECT RAISE(ABORT,'immutable Recovery numbered retention'); END;
CREATE TRIGGER restore_recovery_numbered_no_delete BEFORE DELETE ON restore_recovery_numbered
BEGIN SELECT RAISE(ABORT,'retained Recovery numbered stage'); END;
"""

_ORIGINS = "'cancel-pause','apply-pause','materialize-pause','recovery-pause','recovery-materialize-pause'"
_SAFETY_ORIGINS = ",'recovery-safety-pause','recovery-safety-materialize-pause'"
_LATEST = """(SELECT max(generation) FROM restore_recovery_generation
                         WHERE operation=a.operation)"""

DDL = (
    restore_safety_done_schema.DDL.replace(
        f"'{restore_safety_done_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        "CREATE TABLE restore_safety_attempt(\n    operation BLOB NOT NULL UNIQUE,",
        "CREATE TABLE restore_safety_attempt(\n    operation BLOB NOT NULL,",
        1,
    )
    .replace(_ORIGINS + ")", _ORIGINS + _SAFETY_ORIGINS + ")")
    .replace(
        "'recovery-safety-complete-pause') AND NEW.action='retry'",
        "'recovery-safety-complete-pause','recovery-safety-pause') AND NEW.action='retry'",
        1,
    )
    .replace(
        """      AND (NEW.action!='recovery-pause' OR NOT EXISTS(
          SELECT 1 FROM restore_safety_attempt a WHERE a.operation=NEW.operation))
""",
        "",
        1,
    )
    .replace(
        "AND a.ready_serial<=previous.serial",
        f"AND a.generation={_LATEST} AND a.ready_serial<=previous.serial",
        1,
    )
    .replace(
        "AND e.serial>=a.ready_serial",
        f"AND a.generation={_LATEST} AND e.serial>=a.ready_serial",
        1,
    )
    .replace(
        "      AND e.phase='paused'\n",
        """      AND e.phase='paused'
      AND NOT EXISTS(
          SELECT 1 FROM restore_safety_ready r
          WHERE r.operation=i.operation AND r.generation<i.generation
            AND NOT EXISTS(SELECT 1 FROM restore_recovery_numbered n
                           WHERE n.operation=i.operation AND n.paused_serial=i.paused_serial
                             AND n.generation=r.generation AND n.native=r.native))
""",
        1,
    )
    .replace(
        "UNION ALL SELECT operation,paused_serial,'recovery-stage-evidence',stage_evidence FROM restore_recovery_intent;",
        """UNION ALL SELECT operation,paused_serial,'recovery-stage-evidence',stage_evidence FROM restore_recovery_intent
    UNION ALL SELECT operation,paused_serial,'recovery-stage',state FROM restore_recovery_numbered
    UNION ALL SELECT operation,paused_serial,'recovery-stage-evidence',evidence FROM restore_recovery_numbered;""",
        1,
    )
    + _NUMBERED
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
