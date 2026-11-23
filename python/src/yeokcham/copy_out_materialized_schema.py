"""Fresh profile for a verified installed copy-out State at Materialized."""

import sqlite3
from contextlib import closing
from functools import cache

from . import copy_out_applying_schema, detached_schema
from .private_schema import schema_rows

PROFILE = "attached-copy-out-materialized-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-copy-out-materialized-v1\n"

_MATERIALIZED = """
CREATE TABLE copy_out_materialized(
    plan BLOB PRIMARY KEY REFERENCES copy_out_published(plan),
    publication BLOB NOT NULL CHECK(length(publication)=32),
    state BLOB NOT NULL CHECK(length(state)=32),
    evidence BLOB NOT NULL CHECK(length(evidence)=32)
) STRICT;

CREATE VIEW copy_out_materialized_pin AS
    SELECT p.* FROM copy_out_applying_pin p JOIN copy_out_materialized m USING(plan);

CREATE TABLE copy_out_materialization_pause(
    plan BLOB PRIMARY KEY REFERENCES copy_out_published(plan),
    publication BLOB NOT NULL CHECK(length(publication)=32)
) STRICT;

CREATE TRIGGER copy_out_materialized_scope BEFORE INSERT ON copy_out_materialized
WHEN NOT EXISTS(
    SELECT 1 FROM copy_out_published p JOIN copy_out_plan c ON c.id=p.plan
    WHERE p.plan=NEW.plan AND p.evidence=NEW.publication AND c.target_state=NEW.state
) OR EXISTS(SELECT 1 FROM copy_out_materialization_pause WHERE plan=NEW.plan)
BEGIN SELECT RAISE(ABORT,'Materialized needs its exact publication, State and unpaused owner'); END;
CREATE TRIGGER copy_out_materialization_pause_scope BEFORE INSERT ON copy_out_materialization_pause
WHEN NOT EXISTS(
    SELECT 1 FROM copy_out_published p
    WHERE p.plan=NEW.plan AND p.evidence=NEW.publication
) OR EXISTS(SELECT 1 FROM copy_out_materialized WHERE plan=NEW.plan)
BEGIN SELECT RAISE(ABORT,'Materialization pause needs its exact pending publication'); END;
"""

DDL = (
    copy_out_applying_schema.DDL.replace(
        f"'{copy_out_applying_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + _MATERIALIZED
    + "".join(
        f"""
CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table}
BEGIN SELECT RAISE(ABORT,'immutable copy-out Materialized record'); END;
CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table}
BEGIN SELECT RAISE(ABORT,'retained copy-out Materialized record'); END;
"""
        for table in ("copy_out_materialized", "copy_out_materialization_pause")
    )
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
