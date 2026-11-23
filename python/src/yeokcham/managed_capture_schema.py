"""Managed registration and last observation in a fresh attached profile."""

import sqlite3
from contextlib import closing
from functools import cache

from . import copy_out_recovery_schema, detached_schema
from .private_schema import schema_rows

PROFILE = "attached-managed-capture-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-managed-capture-v1\n"

DDL = (
    copy_out_recovery_schema.DDL.replace(
        f"'{copy_out_recovery_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + """
CREATE TABLE managed_capture(
    space BLOB PRIMARY KEY REFERENCES space(id),
    paused INTEGER NOT NULL DEFAULT 0 CHECK(paused IN (0,1)),
    last_seq INTEGER,
    checked_ns INTEGER CHECK(checked_ns>=0),
    failure TEXT,
    detail TEXT,
    attempt BLOB CHECK(length(attempt)=32),
    FOREIGN KEY(space,last_seq) REFERENCES save(space,seq),
    CHECK((failure IS NULL)=(detail IS NULL))
) STRICT;
"""
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
