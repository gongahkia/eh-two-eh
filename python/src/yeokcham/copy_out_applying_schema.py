"""Fresh profile for copy-out Applying authority and one native publication."""

import sqlite3
from contextlib import closing
from functools import cache

from . import copy_out_prepared_schema, detached_schema
from .private_schema import schema_rows

PROFILE = "attached-copy-out-applying-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-copy-out-applying-v1\n"

_APPLYING = """
CREATE TABLE copy_out_applying(
    plan BLOB PRIMARY KEY REFERENCES copy_out_prepared(plan),
    operation BLOB NOT NULL UNIQUE CHECK(length(operation)=16),
    token BLOB NOT NULL UNIQUE REFERENCES copy_out_stage_attempt(token),
    evidence BLOB NOT NULL CHECK(length(evidence)=32)
) STRICT;

CREATE VIEW copy_out_applying_pin AS
    SELECT p.* FROM copy_out_prepared_pin p JOIN copy_out_applying a USING(plan);

CREATE TABLE copy_out_published(
    plan BLOB PRIMARY KEY REFERENCES copy_out_applying(plan),
    evidence BLOB NOT NULL CHECK(length(evidence)=32)
) STRICT;

CREATE TABLE copy_out_publication_pause(
    plan BLOB PRIMARY KEY REFERENCES copy_out_applying(plan),
    code TEXT NOT NULL CHECK(code IN ('DestinationExists','RecoveryRequired'))
) STRICT;

CREATE TRIGGER copy_out_applying_scope BEFORE INSERT ON copy_out_applying
WHEN NOT EXISTS(
    SELECT 1 FROM copy_out_prepared p WHERE p.plan=NEW.plan
      AND p.operation=NEW.operation AND p.token=NEW.token AND p.evidence=NEW.evidence
)
BEGIN SELECT RAISE(ABORT,'Applying needs the exact Prepared copy-out'); END;
CREATE TRIGGER copy_out_published_scope BEFORE INSERT ON copy_out_published
WHEN EXISTS(SELECT 1 FROM copy_out_publication_pause WHERE plan=NEW.plan)
BEGIN SELECT RAISE(ABORT,'paused copy-out needs explicit Recovery'); END;
CREATE TRIGGER copy_out_publication_pause_scope BEFORE INSERT ON copy_out_publication_pause
WHEN EXISTS(SELECT 1 FROM copy_out_published WHERE plan=NEW.plan)
BEGIN SELECT RAISE(ABORT,'published copy-out receipt is historical'); END;
"""

DDL = (
    copy_out_prepared_schema.DDL.replace(
        f"'{copy_out_prepared_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + _APPLYING
    + "".join(
        f"""
CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table}
BEGIN SELECT RAISE(ABORT,'immutable copy-out Applying record'); END;
CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table}
BEGIN SELECT RAISE(ABORT,'retained copy-out Applying record'); END;
"""
        for table in (
            "copy_out_applying",
            "copy_out_published",
            "copy_out_publication_pause",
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
