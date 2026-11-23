"""Fresh local schema for durable reference publication and acceptance."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, rebound_restore_schema
from .private_schema import schema_rows

PROFILE = "attached-reference-workflow-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-reference-workflow-v1\n"

DDL = (
    rebound_restore_schema.DDL.replace(
        f"'{rebound_restore_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + """
CREATE TABLE workflow_authority(
    generation INTEGER PRIMARY KEY CHECK(generation>=0),
    root BLOB NOT NULL CHECK(length(root)=32),
    proof BLOB NOT NULL CHECK(length(proof) BETWEEN 1 AND 8388608)
) STRICT;
CREATE TABLE workflow_basis(
    record BLOB PRIMARY KEY CHECK(length(record)=32),
    snapshot BLOB NOT NULL CHECK(length(snapshot)=32)
) STRICT;
CREATE TABLE workflow_branch(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    genesis BLOB NOT NULL REFERENCES workflow_basis(record),
    current BLOB NOT NULL REFERENCES workflow_basis(record)
) STRICT;
CREATE TABLE workflow_candidate(
    record BLOB PRIMARY KEY CHECK(length(record)=32),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 2097408),
    snapshot BLOB NOT NULL CHECK(length(snapshot)=32)
) STRICT;
CREATE TABLE workflow_outbox(
    space BLOB NOT NULL,
    key BLOB NOT NULL CHECK(length(key) BETWEEN 1 AND 128),
    request BLOB NOT NULL CHECK(length(request)=32),
    seq INTEGER NOT NULL,
    intent BLOB NOT NULL CHECK(length(intent) BETWEEN 1 AND 2097216),
    snapshot BLOB NOT NULL CHECK(length(snapshot)=32),
    PRIMARY KEY(space,key),
    FOREIGN KEY(space,seq) REFERENCES save(space,seq)
) STRICT;
CREATE TABLE workflow_published(
    space BLOB NOT NULL,
    key BLOB NOT NULL,
    candidate BLOB NOT NULL REFERENCES workflow_candidate(record),
    PRIMARY KEY(space,key),
    FOREIGN KEY(space,key) REFERENCES workflow_outbox(space,key)
) STRICT;
CREATE TABLE workflow_accepted(
    key BLOB PRIMARY KEY CHECK(length(key) BETWEEN 1 AND 128),
    result BLOB NOT NULL UNIQUE REFERENCES workflow_basis(record),
    parent BLOB NOT NULL REFERENCES workflow_basis(record),
    candidate BLOB NOT NULL REFERENCES workflow_candidate(record),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 1024)
) STRICT;
CREATE TRIGGER workflow_published_exact BEFORE INSERT ON workflow_published
WHEN NOT EXISTS(
    SELECT 1 FROM workflow_outbox o JOIN workflow_candidate c ON o.snapshot=c.snapshot
        WHERE o.space=NEW.space AND o.key=NEW.key AND c.record=NEW.candidate
)
BEGIN SELECT RAISE(ABORT,'published State differs from outbox'); END;
CREATE TRIGGER workflow_accepted_exact BEFORE INSERT ON workflow_accepted
WHEN NOT EXISTS(
    SELECT 1 FROM workflow_branch b JOIN workflow_basis p ON p.record=NEW.result
        JOIN workflow_candidate c ON c.snapshot=p.snapshot
        WHERE b.current=NEW.parent AND c.record=NEW.candidate
)
BEGIN SELECT RAISE(ABORT,'acceptance requires current parent and exact State'); END;
CREATE TRIGGER workflow_branch_advance BEFORE UPDATE ON workflow_branch
WHEN NEW.singleton IS NOT OLD.singleton OR NEW.genesis IS NOT OLD.genesis OR NOT EXISTS(
    SELECT 1 FROM workflow_accepted WHERE result=NEW.current AND parent=OLD.current
)
BEGIN SELECT RAISE(ABORT,'branch needs exact accepted parent'); END;
CREATE TRIGGER workflow_branch_no_delete BEFORE DELETE ON workflow_branch
BEGIN SELECT RAISE(ABORT,'retained branch'); END;
"""
    + "".join(
        f"CREATE TRIGGER {table}_no_{operation.lower()} BEFORE {operation} ON {table}\n"
        "BEGIN SELECT RAISE(ABORT,'immutable workflow fact'); END;\n"
        for table in (
            "workflow_authority",
            "workflow_basis",
            "workflow_candidate",
            "workflow_outbox",
            "workflow_published",
            "workflow_accepted",
        )
        for operation in ("UPDATE", "DELETE")
    )
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
