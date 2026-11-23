"""Fresh profile for restore authority bound to a confirmed rebind."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, managed_rebind_schema
from .private_schema import schema_rows

PROFILE = "attached-rebound-restore-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-rebound-restore-v1\n"

DDL = (
    managed_rebind_schema.DDL.replace(
        f"'{managed_rebind_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + """
CREATE TABLE restore_rebind(
    intent BLOB PRIMARY KEY REFERENCES restore_plan_intent(id),
    rebind BLOB NOT NULL REFERENCES rebind_activation(plan)
) STRICT;
CREATE TRIGGER restore_rebind_scope BEFORE INSERT ON restore_rebind
WHEN NOT EXISTS(
    SELECT 1 FROM restore_plan_intent i JOIN rebind_activation a ON a.space=i.space
      WHERE i.id=NEW.intent AND a.plan=NEW.rebind AND a.generation=(
        SELECT max(generation) FROM rebind_activation WHERE space=i.space
      )
)
BEGIN SELECT RAISE(ABORT,'restore intent needs current rebind'); END;
CREATE TRIGGER restore_rebind_prepared BEFORE INSERT ON restore_prepared
WHEN (SELECT r.rebind FROM restore_operation o LEFT JOIN restore_rebind r ON r.intent=o.intent
      WHERE o.id=NEW.operation) IS NOT (
        SELECT plan FROM rebind_activation WHERE space=NEW.space ORDER BY generation DESC LIMIT 1
      )
BEGIN SELECT RAISE(ABORT,'restore preparation uses an obsolete attachment'); END;
CREATE TRIGGER restore_rebind_no_update BEFORE UPDATE ON restore_rebind
BEGIN SELECT RAISE(ABORT,'immutable restore rebind'); END;
CREATE TRIGGER restore_rebind_no_delete BEFORE DELETE ON restore_rebind
BEGIN SELECT RAISE(ABORT,'immutable restore rebind'); END;
"""
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
