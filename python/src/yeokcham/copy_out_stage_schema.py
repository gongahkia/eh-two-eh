"""Fresh profile for immutable copy-out build attempts and their verified stage."""

import sqlite3
from contextlib import closing
from functools import cache

from . import copy_out_plan_schema, detached_schema
from .copy_out_stage_control import MAX_BINDING_BYTES, MAX_CLAIM_BYTES
from .private_schema import schema_rows

PROFILE = "attached-copy-out-staged-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-copy-out-staged-v1\n"

_STAGE = f"""
CREATE TABLE copy_out_stage_request(
    plan BLOB PRIMARY KEY REFERENCES copy_out_plan(id),
    operation BLOB NOT NULL UNIQUE CHECK(length(operation)=16)
) STRICT;

CREATE TABLE copy_out_stage_attempt(
    token BLOB PRIMARY KEY CHECK(length(token)=16),
    plan BLOB NOT NULL REFERENCES copy_out_stage_request(plan),
    UNIQUE(plan,token)
) STRICT;

CREATE TABLE copy_out_staged(
    plan BLOB PRIMARY KEY,
    token BLOB NOT NULL,
    binding BLOB NOT NULL CHECK(length(binding) BETWEEN 1 AND {MAX_BINDING_BYTES}),
    marker BLOB NOT NULL CHECK(length(marker) BETWEEN 1 AND {MAX_CLAIM_BYTES}),
    evidence BLOB NOT NULL CHECK(length(evidence)=32),
    FOREIGN KEY(plan,token) REFERENCES copy_out_stage_attempt(plan,token)
) STRICT;

CREATE TRIGGER copy_out_stage_attempt_open BEFORE INSERT ON copy_out_stage_attempt
WHEN EXISTS(SELECT 1 FROM copy_out_staged WHERE plan=NEW.plan)
BEGIN SELECT RAISE(ABORT,'copy-out Plan already has a sealed stage'); END;
"""

DDL = (
    copy_out_plan_schema.DDL.replace(
        f"'{copy_out_plan_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + _STAGE
    + "".join(
        f"""
CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table}
BEGIN SELECT RAISE(ABORT,'immutable copy-out stage record'); END;
CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table}
BEGIN SELECT RAISE(ABORT,'retained copy-out stage record'); END;
"""
        for table in (
            "copy_out_stage_request",
            "copy_out_stage_attempt",
            "copy_out_staged",
        )
    )
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
