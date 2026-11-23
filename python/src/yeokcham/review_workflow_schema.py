"""Fresh workflow profile retaining signed review policies and decisions."""

import sqlite3
from contextlib import closing
from functools import cache

from . import archive_workflow_schema, detached_schema
from .private_schema import schema_rows

PROFILE = "attached-reviewed-workflow-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-reviewed-workflow-v1\n"
DDL = (
    archive_workflow_schema.DDL.replace(
        f"'{archive_workflow_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + """
CREATE TABLE workflow_policy(
    generation INTEGER PRIMARY KEY CHECK(generation>=0),
    id BLOB NOT NULL UNIQUE CHECK(length(id)=32),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 65536),
    signature BLOB NOT NULL CHECK(length(signature)=64)
) STRICT;
CREATE TABLE workflow_review(
    revision INTEGER PRIMARY KEY CHECK(revision>=0),
    policy BLOB NOT NULL REFERENCES workflow_policy(id),
    request BLOB NOT NULL CHECK(length(request)=32),
    id BLOB NOT NULL UNIQUE CHECK(length(id)=32),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 32768),
    signature BLOB NOT NULL CHECK(length(signature)=64)
) STRICT;
CREATE INDEX workflow_review_scope ON workflow_review(policy,request);
"""
    + "".join(
        f"CREATE TRIGGER {table}_no_{op.lower()} BEFORE {op} ON {table}\n"
        "BEGIN SELECT RAISE(ABORT,'immutable review fact'); END;\n"
        for table in ("workflow_policy", "workflow_review")
        for op in ("UPDATE", "DELETE")
    )
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
