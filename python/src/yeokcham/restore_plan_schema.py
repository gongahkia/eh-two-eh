"""Exact fresh profile for durable restore intent in the same private database."""

import sqlite3
from contextlib import closing
from functools import cache

from . import attachment_schema, detached_schema
from .private_schema import schema_rows

PROFILE = "attached-plan-intent-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-plan-intent-v1\n"

_INTENT = """
CREATE TABLE restore_plan_intent(
    id BLOB PRIMARY KEY CHECK(length(id)=32),
    space BLOB NOT NULL REFERENCES space(id),
    key BLOB NOT NULL CHECK(length(key) BETWEEN 1 AND 128),
    attachment_claim BLOB NOT NULL REFERENCES attachment_active(claim),
    attachment_seal BLOB NOT NULL,
    attachment_token BLOB NOT NULL CHECK(length(attachment_token)=16),
    expected_version INTEGER NOT NULL CHECK(expected_version>=0),
    source_seq INTEGER NOT NULL,
    source_state BLOB NOT NULL,
    expected_next INTEGER CHECK(expected_next BETWEEN 0 AND 9223372036854775806),
    target_seq INTEGER NOT NULL,
    target_state BLOB NOT NULL,
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 512),
    UNIQUE(space,key),
    FOREIGN KEY(attachment_claim,attachment_seal) REFERENCES attachment_seal(claim,id),
    FOREIGN KEY(space,source_seq,source_state) REFERENCES save(space,seq,snapshot),
    FOREIGN KEY(space,target_seq,target_state) REFERENCES save(space,seq,snapshot)
) STRICT;
CREATE TRIGGER restore_plan_scope BEFORE INSERT ON restore_plan_intent
WHEN NOT EXISTS(
    SELECT 1 FROM space w
    JOIN attachment_claim c ON c.space=w.id
    JOIN attachment_active a ON a.claim=c.id
    WHERE w.id=NEW.space AND c.id=NEW.attachment_claim
      AND c.token=NEW.attachment_token AND a.seal=NEW.attachment_seal
      AND w.version=NEW.expected_version AND w.cursor=NEW.source_seq
      AND w.next_seq IS NEW.expected_next
)
BEGIN SELECT RAISE(ABORT,'restore intent scope or Space preimage changed'); END;
CREATE TRIGGER restore_plan_no_update BEFORE UPDATE ON restore_plan_intent
BEGIN SELECT RAISE(ABORT,'immutable restore intent'); END;
CREATE TRIGGER restore_plan_no_delete BEFORE DELETE ON restore_plan_intent
BEGIN SELECT RAISE(ABORT,'retained restore intent'); END;
"""
DDL = (
    attachment_schema.DDL.replace(f"'{attachment_schema.PROFILE}'", f"'{PROFILE}'")
    + _INTENT
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
