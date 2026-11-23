"""Fresh profile for the durable copy-out result and terminal retention owner."""

import sqlite3
from contextlib import closing
from functools import cache

from . import copy_out_materialized_schema, detached_schema
from .private_schema import schema_rows

PROFILE = "attached-copy-out-completed-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-copy-out-completed-v1\n"

_COMPLETED = """
CREATE TABLE copy_out_result(
    plan BLOB PRIMARY KEY REFERENCES copy_out_materialized(plan),
    materialized BLOB NOT NULL CHECK(length(materialized)=32)
) STRICT;
CREATE TABLE copy_out_result_pause(
    plan BLOB PRIMARY KEY REFERENCES copy_out_materialized(plan),
    materialized BLOB NOT NULL CHECK(length(materialized)=32)
) STRICT;
CREATE TABLE copy_out_completed(
    plan BLOB PRIMARY KEY REFERENCES copy_out_result(plan),
    materialized BLOB NOT NULL CHECK(length(materialized)=32),
    operation BLOB NOT NULL UNIQUE CHECK(length(operation)=16),
    token BLOB NOT NULL UNIQUE REFERENCES copy_out_stage_attempt(token),
    state BLOB NOT NULL CHECK(length(state)=32)
) STRICT;
CREATE TABLE copy_out_completion_pause(
    plan BLOB PRIMARY KEY REFERENCES copy_out_result(plan),
    materialized BLOB NOT NULL CHECK(length(materialized)=32)
) STRICT;

CREATE VIEW copy_out_pending_pin AS
    SELECT p.id AS plan,r.operation,p.space,p.key,p.target_state AS root
    FROM copy_out_plan p LEFT JOIN copy_out_stage_request r ON r.plan=p.id
    WHERE NOT EXISTS(SELECT 1 FROM copy_out_completed c WHERE c.plan=p.id);
CREATE VIEW copy_out_completed_pin AS
    SELECT c.operation,c.plan,p.space,p.key,c.state AS root
    FROM copy_out_completed c JOIN copy_out_plan p ON p.id=c.plan;
CREATE VIEW copy_out_root_pin AS
    SELECT 'pending' AS owner_kind,plan AS owner,operation,plan,space,key,root
    FROM copy_out_pending_pin
    UNION ALL
    SELECT 'completed',operation,operation,plan,space,key,root FROM copy_out_completed_pin;
CREATE VIEW copy_out_completed_attempt AS
    SELECT c.operation,a.plan,a.token,(a.token=c.token) AS sealed
    FROM copy_out_stage_attempt a JOIN copy_out_completed c USING(plan);

-- Historical associations stay immutable; these views now expose pending ownership only.
DROP VIEW copy_out_plan_pin;
CREATE VIEW copy_out_plan_pin AS
    SELECT plan,space,root FROM copy_out_pending_pin;
DROP VIEW copy_out_prepared_pin;
CREATE VIEW copy_out_prepared_pin AS
    SELECT r.operation,r.plan,p.space,p.key,p.root
    FROM copy_out_prepared r JOIN copy_out_pending_pin p USING(plan);

CREATE TRIGGER copy_out_result_scope BEFORE INSERT ON copy_out_result
WHEN NOT EXISTS(SELECT 1 FROM copy_out_materialized m
                WHERE m.plan=NEW.plan AND m.evidence=NEW.materialized)
 OR EXISTS(SELECT 1 FROM copy_out_result_pause WHERE plan=NEW.plan)
BEGIN SELECT RAISE(ABORT,'copy-out result needs its exact unpaused Materialized proof'); END;
CREATE TRIGGER copy_out_result_pause_scope BEFORE INSERT ON copy_out_result_pause
WHEN NOT EXISTS(SELECT 1 FROM copy_out_materialized m
                WHERE m.plan=NEW.plan AND m.evidence=NEW.materialized)
 OR EXISTS(SELECT 1 FROM copy_out_result WHERE plan=NEW.plan)
BEGIN SELECT RAISE(ABORT,'result pause needs its exact pending Materialized proof'); END;
CREATE TRIGGER copy_out_completed_scope BEFORE INSERT ON copy_out_completed
WHEN NOT EXISTS(
    SELECT 1 FROM copy_out_result r JOIN copy_out_materialized m USING(plan)
    JOIN copy_out_staged s USING(plan) JOIN copy_out_pending_pin p USING(plan)
    WHERE r.plan=NEW.plan AND r.materialized=NEW.materialized AND m.evidence=NEW.materialized
      AND p.operation=NEW.operation AND s.token=NEW.token AND p.root=NEW.state AND m.state=NEW.state
) OR EXISTS(SELECT 1 FROM copy_out_completion_pause WHERE plan=NEW.plan)
BEGIN SELECT RAISE(ABORT,'Completed needs its exact result, sealed attempt and pending root'); END;
CREATE TRIGGER copy_out_completion_pause_scope BEFORE INSERT ON copy_out_completion_pause
WHEN NOT EXISTS(SELECT 1 FROM copy_out_result r
                WHERE r.plan=NEW.plan AND r.materialized=NEW.materialized)
 OR EXISTS(SELECT 1 FROM copy_out_completed WHERE plan=NEW.plan)
BEGIN SELECT RAISE(ABORT,'completion pause needs its exact pending result'); END;
"""

DDL = (
    copy_out_materialized_schema.DDL.replace(
        f"'{copy_out_materialized_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + _COMPLETED
    + "".join(
        f"""
CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table}
BEGIN SELECT RAISE(ABORT,'immutable copy-out result or retention record'); END;
CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table}
BEGIN SELECT RAISE(ABORT,'retained copy-out result or retention record'); END;
"""
        for table in (
            "copy_out_result",
            "copy_out_result_pause",
            "copy_out_completed",
            "copy_out_completion_pause",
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
