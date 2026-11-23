"""Fresh profile for copy-out Plans owned by the retained Save store."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_partial_recovery_schema
from .copy_out_plan import MAX_PLAN_BYTES
from .private_schema import schema_rows

PROFILE = "attached-copy-out-plan-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-copy-out-plan-v1\n"

_PLAN = f"""
CREATE TABLE copy_out_plan(
    id BLOB PRIMARY KEY CHECK(length(id)=32),
    space BLOB NOT NULL,
    key BLOB NOT NULL CHECK(length(key) BETWEEN 1 AND 128),
    target_seq INTEGER NOT NULL,
    target_state BLOB NOT NULL CHECK(length(target_state)=32),
    parent BLOB NOT NULL CHECK(length(parent) BETWEEN 1 AND 16384),
    leaf BLOB NOT NULL CHECK(length(leaf) BETWEEN 1 AND 255),
    store_root BLOB NOT NULL CHECK(length(store_root) BETWEEN 1 AND 256),
    source_claim BLOB CHECK(length(source_claim)=32),
    source_seal BLOB CHECK(length(source_seal)=32),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND {MAX_PLAN_BYTES}),
    UNIQUE(space,key),
    CHECK((source_claim IS NULL)=(source_seal IS NULL)),
    FOREIGN KEY(space,target_seq,target_state) REFERENCES save(space,seq,snapshot),
    FOREIGN KEY(source_claim,source_seal) REFERENCES attachment_seal(claim,id)
) STRICT;

CREATE VIEW copy_out_plan_pin AS
    SELECT id AS plan,space,target_state AS root FROM copy_out_plan;

CREATE TRIGGER copy_out_plan_scope BEFORE INSERT ON copy_out_plan
WHEN NOT EXISTS(
    SELECT 1 FROM space w
    LEFT JOIN attachment_claim c ON c.space=w.id
    LEFT JOIN attachment_active a ON a.claim=c.id
    WHERE w.id=NEW.space AND a.claim IS NEW.source_claim AND a.seal IS NEW.source_seal
)
BEGIN SELECT RAISE(ABORT,'copy-out Plan needs the exact source Space attachment'); END;
CREATE TRIGGER copy_out_plan_no_update BEFORE UPDATE ON copy_out_plan
BEGIN SELECT RAISE(ABORT,'immutable copy-out Plan'); END;
CREATE TRIGGER copy_out_plan_no_delete BEFORE DELETE ON copy_out_plan
BEGIN SELECT RAISE(ABORT,'retained copy-out Plan'); END;
"""

DDL = (
    restore_partial_recovery_schema.DDL.replace(
        f"'{restore_partial_recovery_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + _PLAN
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
