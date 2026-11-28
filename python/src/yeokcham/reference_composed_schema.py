"""Local reference schema that retains exact composed acceptance receipts."""

import sqlite3
from contextlib import closing
from functools import cache

from . import reference_workflow_schema
from .private_schema import schema_rows

PROFILE = "attached-reference-workflow-v2"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-reference-workflow-v2\n"

COMPOSITION = """
CREATE TABLE workflow_composed(
    key BLOB PRIMARY KEY CHECK(length(key) BETWEEN 1 AND 128),
    result BLOB NOT NULL UNIQUE REFERENCES workflow_basis(record),
    parent BLOB NOT NULL REFERENCES workflow_basis(record),
    count INTEGER NOT NULL CHECK(count BETWEEN 2 AND 64),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 4096)
) STRICT;
CREATE TABLE workflow_composed_selection(
    result BLOB NOT NULL REFERENCES workflow_composed(result),
    candidate BLOB NOT NULL REFERENCES workflow_candidate(record),
    PRIMARY KEY(result,candidate)
) STRICT;
CREATE TRIGGER workflow_direct_key BEFORE INSERT ON workflow_accepted
WHEN EXISTS(SELECT 1 FROM workflow_composed WHERE key=NEW.key)
BEGIN SELECT RAISE(ABORT,'acceptance key already used'); END;
CREATE TRIGGER workflow_composed_exact BEFORE INSERT ON workflow_composed
WHEN NOT EXISTS(SELECT 1 FROM workflow_branch WHERE current=NEW.parent)
    OR EXISTS(SELECT 1 FROM workflow_accepted WHERE key=NEW.key)
BEGIN SELECT RAISE(ABORT,'composed acceptance requires current parent and unused key'); END;
CREATE TRIGGER workflow_composed_selection_exact BEFORE INSERT ON workflow_composed_selection
WHEN NOT EXISTS(
    SELECT 1 FROM workflow_composed a JOIN workflow_branch b ON b.current=a.parent
      WHERE a.result=NEW.result AND a.count>(
          SELECT count(*) FROM workflow_composed_selection s WHERE s.result=a.result
      )
)
BEGIN SELECT RAISE(ABORT,'selection exceeds composed receipt'); END;
DROP TRIGGER workflow_branch_advance;
CREATE TRIGGER workflow_branch_advance BEFORE UPDATE ON workflow_branch
WHEN NEW.singleton IS NOT OLD.singleton OR NEW.genesis IS NOT OLD.genesis OR (
    NOT EXISTS(
        SELECT 1 FROM workflow_accepted WHERE result=NEW.current AND parent=OLD.current
    ) AND NOT EXISTS(
        SELECT 1 FROM workflow_composed a WHERE a.result=NEW.current AND a.parent=OLD.current
          AND a.count=(SELECT count(*) FROM workflow_composed_selection s WHERE s.result=a.result)
    )
)
BEGIN SELECT RAISE(ABORT,'branch needs exact accepted parent'); END;
""" + "".join(
    f"CREATE TRIGGER {table}_no_{operation.lower()} BEFORE {operation} ON {table}\n"
    "BEGIN SELECT RAISE(ABORT,'immutable workflow fact'); END;\n"
    for table in ("workflow_composed", "workflow_composed_selection")
    for operation in ("UPDATE", "DELETE")
)

DDL = (
    reference_workflow_schema.DDL.replace(
        f"'{reference_workflow_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + COMPOSITION
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    reference_workflow_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
