"""Fresh profile retaining imported accepted facts and exact reconciliation."""

import sqlite3
from contextlib import closing
from functools import cache

from . import reference_composed_schema
from .private_schema import schema_rows

PROFILE = "attached-reference-workflow-v3"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-reference-workflow-v3\n"
DDL = (
    reference_composed_schema.DDL.replace(
        f"'{reference_composed_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + """
CREATE TABLE workflow_peer_record(
    record BLOB PRIMARY KEY REFERENCES workflow_basis(record),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 65536),
    parents INTEGER NOT NULL CHECK(parents BETWEEN 1 AND 64)
) STRICT;
CREATE TABLE workflow_peer_parent(
    record BLOB NOT NULL REFERENCES workflow_peer_record(record),
    parent BLOB NOT NULL REFERENCES workflow_basis(record),
    PRIMARY KEY(record,parent),
    CHECK(record!=parent)
) STRICT;
CREATE INDEX workflow_peer_parent_reverse ON workflow_peer_parent(parent);
CREATE TABLE workflow_reconciled(
    key BLOB PRIMARY KEY CHECK(length(key) BETWEEN 1 AND 128),
    result BLOB NOT NULL UNIQUE REFERENCES workflow_basis(record),
    previous BLOB NOT NULL REFERENCES workflow_basis(record),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 65536),
    CHECK(result!=previous)
) STRICT;
CREATE TABLE workflow_checkout(
    space BLOB PRIMARY KEY REFERENCES space(id),
    record BLOB NOT NULL REFERENCES workflow_basis(record)
) STRICT;
CREATE VIEW workflow_parent AS
    SELECT result AS record,parent FROM workflow_accepted
    UNION ALL SELECT result,parent FROM workflow_composed
    UNION ALL SELECT record,parent FROM workflow_peer_parent;
CREATE VIEW workflow_head AS
    SELECT record FROM workflow_basis b
    WHERE NOT EXISTS(SELECT 1 FROM workflow_parent p WHERE p.parent=b.record);
CREATE TRIGGER workflow_peer_parent_bound BEFORE INSERT ON workflow_peer_parent
WHEN (SELECT count(*) FROM workflow_peer_parent WHERE record=NEW.record)
     >= (SELECT parents FROM workflow_peer_record WHERE record=NEW.record)
BEGIN SELECT RAISE(ABORT,'accepted parent coverage exceeded'); END;
CREATE TRIGGER workflow_direct_requires_head BEFORE INSERT ON workflow_accepted
WHEN EXISTS(SELECT 1 FROM workflow_head WHERE record!=NEW.result AND record!=NEW.parent)
  OR EXISTS(SELECT 1 FROM workflow_reconciled WHERE key=NEW.key)
BEGIN SELECT RAISE(ABORT,'direct acceptance needs the sole head and fresh key'); END;
CREATE TRIGGER workflow_composed_requires_head BEFORE INSERT ON workflow_composed
WHEN EXISTS(SELECT 1 FROM workflow_head WHERE record!=NEW.result AND record!=NEW.parent)
  OR EXISTS(SELECT 1 FROM workflow_reconciled WHERE key=NEW.key)
BEGIN SELECT RAISE(ABORT,'composed acceptance needs the sole head and fresh key'); END;
CREATE TRIGGER workflow_reconciled_exact BEFORE INSERT ON workflow_reconciled
WHEN NOT EXISTS(SELECT 1 FROM workflow_branch WHERE current=NEW.previous)
  OR EXISTS(SELECT 1 FROM workflow_accepted WHERE key=NEW.key)
  OR EXISTS(SELECT 1 FROM workflow_composed WHERE key=NEW.key)
  OR EXISTS(SELECT 1 FROM workflow_head WHERE record!=NEW.result)
  OR NOT EXISTS(SELECT 1 FROM workflow_head WHERE record=NEW.result)
  OR EXISTS(SELECT 1 FROM workflow_peer_record r WHERE r.record=NEW.result
            AND r.parents!=(SELECT count(*) FROM workflow_peer_parent p WHERE p.record=r.record))
BEGIN SELECT RAISE(ABORT,'reconciliation needs an exact successor of all heads'); END;
DROP TRIGGER workflow_branch_advance;
CREATE TRIGGER workflow_branch_advance BEFORE UPDATE ON workflow_branch
WHEN NEW.singleton IS NOT OLD.singleton OR NEW.genesis IS NOT OLD.genesis OR (
    NOT EXISTS(
        SELECT 1 FROM workflow_accepted WHERE result=NEW.current AND parent=OLD.current
    ) AND NOT EXISTS(
        SELECT 1 FROM workflow_composed a WHERE a.result=NEW.current AND a.parent=OLD.current
          AND a.count=(SELECT count(*) FROM workflow_composed_selection s WHERE s.result=a.result)
    ) AND NOT EXISTS(
        SELECT 1 FROM workflow_reconciled WHERE result=NEW.current AND previous=OLD.current
    )
)
BEGIN SELECT RAISE(ABORT,'branch needs exact accepted parent'); END;
"""
    + "".join(
        f"CREATE TRIGGER {table}_no_{operation.lower()} BEFORE {operation} ON {table}\n"
        "BEGIN SELECT RAISE(ABORT,'immutable accepted history'); END;\n"
        for table in (
            "workflow_peer_record",
            "workflow_peer_parent",
            "workflow_reconciled",
            "workflow_checkout",
        )
        for operation in ("UPDATE", "DELETE")
    )
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    reference_composed_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
