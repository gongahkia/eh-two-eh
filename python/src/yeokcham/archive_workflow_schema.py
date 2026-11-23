"""Fresh workflow profile with immutable archive requests and history pins."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, reference_workflow_schema
from .private_schema import schema_rows

PROFILE = "attached-archive-workflow-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-archive-workflow-v1\n"
DDL = (
    reference_workflow_schema.DDL.replace(
        f"'{reference_workflow_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + """
CREATE TABLE archive_request(
    generation INTEGER PRIMARY KEY CHECK(generation>=0),
    key BLOB NOT NULL UNIQUE CHECK(length(key) BETWEEN 1 AND 128),
    account BLOB NOT NULL CHECK(length(account)=32),
    epoch BLOB NOT NULL CHECK(length(epoch)=32),
    receipt_key BLOB NOT NULL CHECK(length(receipt_key)=32),
    image BLOB NOT NULL CHECK(length(image)=32),
    digest BLOB NOT NULL CHECK(length(digest)=32),
    saves INTEGER NOT NULL CHECK(saves BETWEEN 0 AND 4096)
) STRICT;
CREATE TABLE archive_save_pin(
    generation INTEGER NOT NULL REFERENCES archive_request(generation),
    space BLOB NOT NULL CHECK(length(space)=16),
    seq INTEGER NOT NULL CHECK(seq BETWEEN 0 AND 9223372036854775806),
    snapshot BLOB NOT NULL CHECK(length(snapshot)=32),
    PRIMARY KEY(generation,space,seq)
) STRICT;
CREATE TABLE archive_upload(
    generation INTEGER PRIMARY KEY REFERENCES archive_request(generation),
    manifest BLOB NOT NULL CHECK(length(manifest)=32)
) STRICT;
CREATE TABLE archive_receipt(
    generation INTEGER PRIMARY KEY REFERENCES archive_upload(generation),
    signature BLOB NOT NULL CHECK(length(signature)=64),
    objects INTEGER NOT NULL CHECK(objects BETWEEN 0 AND 32768)
) STRICT;
"""
    + "".join(
        f"CREATE TRIGGER {table}_no_{op.lower()} BEFORE {op} ON {table}\n"
        "BEGIN SELECT RAISE(ABORT,'immutable archive fact'); END;\n"
        for table in (
            "archive_request",
            "archive_save_pin",
            "archive_upload",
            "archive_receipt",
        )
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
