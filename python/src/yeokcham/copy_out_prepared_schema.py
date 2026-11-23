"""Fresh profile for durable copy-out Prepared ownership of a sealed stage."""

import sqlite3
from contextlib import closing
from functools import cache

from . import copy_out_stage_schema, detached_schema
from .private_schema import schema_rows

PROFILE = "attached-copy-out-prepared-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-copy-out-prepared-v1\n"

_PREPARED = """
CREATE TABLE copy_out_prepared(
    plan BLOB PRIMARY KEY REFERENCES copy_out_staged(plan),
    operation BLOB NOT NULL UNIQUE CHECK(length(operation)=16),
    token BLOB NOT NULL UNIQUE REFERENCES copy_out_stage_attempt(token),
    evidence BLOB NOT NULL CHECK(length(evidence)=32)
) STRICT;

CREATE VIEW copy_out_prepared_pin AS
    SELECT p.operation,p.plan,c.space,c.key,c.target_state AS root
    FROM copy_out_prepared p JOIN copy_out_plan c ON c.id=p.plan;

CREATE TRIGGER copy_out_prepared_scope BEFORE INSERT ON copy_out_prepared
WHEN NOT EXISTS(
    SELECT 1 FROM copy_out_staged s JOIN copy_out_stage_request r USING(plan)
    WHERE s.plan=NEW.plan AND r.operation=NEW.operation
      AND s.token=NEW.token AND s.evidence=NEW.evidence
)
BEGIN SELECT RAISE(ABORT,'Prepared needs the exact sealed copy-out attempt'); END;
CREATE TRIGGER copy_out_prepared_no_update BEFORE UPDATE ON copy_out_prepared
BEGIN SELECT RAISE(ABORT,'immutable copy-out Prepared receipt'); END;
CREATE TRIGGER copy_out_prepared_no_delete BEFORE DELETE ON copy_out_prepared
BEGIN SELECT RAISE(ABORT,'retained copy-out Prepared receipt'); END;
"""

DDL = (
    copy_out_stage_schema.DDL.replace(
        f"'{copy_out_stage_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + _PREPARED
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
