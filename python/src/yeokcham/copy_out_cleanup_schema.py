"""Fresh profile for verified removal of a completed copy-out locator."""

import sqlite3
from contextlib import closing
from functools import cache

from . import copy_out_completed_schema, detached_schema
from .private_schema import schema_rows

PROFILE = "attached-copy-out-cleanup-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-copy-out-cleanup-v1\n"

DDL = (
    copy_out_completed_schema.DDL.replace(
        f"'{copy_out_completed_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + """
CREATE TABLE copy_out_cleanup(
    plan BLOB PRIMARY KEY REFERENCES copy_out_completed(plan),
    token BLOB NOT NULL UNIQUE REFERENCES copy_out_stage_attempt(token)
) STRICT;
CREATE TRIGGER copy_out_cleanup_scope BEFORE INSERT ON copy_out_cleanup
WHEN NOT EXISTS(SELECT 1 FROM copy_out_completed
                WHERE plan=NEW.plan AND token=NEW.token)
BEGIN SELECT RAISE(ABORT,'cleanup needs its exact completed attempt'); END;
CREATE TRIGGER copy_out_cleanup_no_update BEFORE UPDATE ON copy_out_cleanup
BEGIN SELECT RAISE(ABORT,'immutable cleanup receipt'); END;
CREATE TRIGGER copy_out_cleanup_no_delete BEFORE DELETE ON copy_out_cleanup
BEGIN SELECT RAISE(ABORT,'retained cleanup receipt'); END;
"""
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
