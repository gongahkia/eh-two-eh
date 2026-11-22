"""Fresh profile for ordered Safety moves and retained-slot checkpoints."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_safety_action_schema
from .private_schema import schema_rows

PROFILE = "attached-restore-safety-moves-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-restore-safety-moves-v1\n"

DDL = (
    restore_safety_action_schema.DDL.replace(
        f"'{restore_safety_action_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        "    action BLOB NOT NULL CHECK(length(action) BETWEEN 1 AND 8388608),",
        "    action BLOB NOT NULL CHECK(length(action) BETWEEN 1 AND 8388608),\n"
        "    action_count INTEGER NOT NULL CHECK(action_count BETWEEN 1 AND 8192),",
        1,
    )
    .replace("ordinal=0", "ordinal BETWEEN 0 AND 8191", 1)
    .replace(
        "    PRIMARY KEY(operation,generation,ordinal),",
        "    stage_observation BLOB NOT NULL CHECK(length(stage_observation)=32),\n"
        "    stage_digest BLOB NOT NULL CHECK(length(stage_digest)=32),\n"
        "    PRIMARY KEY(operation,generation,ordinal),",
        1,
    )
    .replace(
        """AND e.action IN ('recovery-safety-ready','recovery-safety-resume')""",
        """AND e.action IN ('recovery-safety-ready','recovery-safety-resume','recovery-safety-ack')
      AND NEW.ordinal<a.action_count
      AND NEW.ordinal=coalesce((SELECT max(ordinal)+1 FROM restore_safety_pair r
          WHERE r.operation=a.operation AND r.generation=a.generation),0)""",
        1,
    )
    .replace(
        "previous.action IN ('recovery-safety-ready','recovery-safety-resume')",
        "previous.action IN ('recovery-safety-ready','recovery-safety-resume','recovery-safety-ack')",
        1,
    )
    .replace(
        "AND a.ready_serial<=previous.serial))",
        """AND a.ready_serial<=previous.serial
                     AND (NEW.action='recovery-safety-ack' OR a.action_count>(
                        SELECT count(*) FROM restore_safety_pair r
                        WHERE r.operation=a.operation AND r.generation=a.generation))))""",
        1,
    )
    .replace(
        "UNION SELECT operation,'pair-observation',observation FROM restore_safety_pair;",
        """UNION SELECT operation,'pair-observation',observation FROM restore_safety_pair
    UNION SELECT operation,'safety-stage-evidence',stage_observation FROM restore_safety_pair;""",
        1,
    )
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
