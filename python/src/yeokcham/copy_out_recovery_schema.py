"""Fresh profile for confirmed Recovery generations under an original copy-out."""

import sqlite3
from contextlib import closing
from functools import cache

from . import copy_out_cleanup_schema, detached_schema
from .private_schema import schema_rows

PROFILE = "attached-copy-out-recovery-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-copy-out-recovery-v1\n"

# The original pauses stay in immutable history. The current views keep the
# existing reader and writer interfaces and suppress a resolved pause only.
_PAUSES = (
    ("publication", "code"),
    ("materialization", "publication"),
    ("result", "materialized"),
    ("completion", "materialized"),
)

_RECOVERY = """
CREATE TABLE copy_out_recovery(
    plan BLOB NOT NULL REFERENCES copy_out_applying(plan),
    generation INTEGER NOT NULL CHECK(generation>0),
    id BLOB NOT NULL UNIQUE CHECK(length(id)=32),
    phase TEXT NOT NULL CHECK(phase IN ('publication','materialization','result','completion')),
    mode TEXT NOT NULL CHECK(mode IN ('stage','installed','retention')),
    placement BLOB NOT NULL CHECK(length(placement) BETWEEN 1 AND 18432),
    evidence BLOB CHECK(length(evidence)=32),
    PRIMARY KEY(plan,generation),
    CHECK((mode='retention')=(phase='completion')),
    CHECK((mode='stage' AND phase='publication') OR mode<>'stage'),
    CHECK((evidence IS NULL)=(phase IN ('result','completion')))
) STRICT;
CREATE TABLE copy_out_recovery_confirmation(
    plan BLOB NOT NULL,
    generation INTEGER NOT NULL,
    id BLOB NOT NULL REFERENCES copy_out_recovery(id),
    PRIMARY KEY(plan,generation),
    FOREIGN KEY(plan,generation) REFERENCES copy_out_recovery(plan,generation)
) STRICT;
CREATE TABLE copy_out_recovered(
    plan BLOB PRIMARY KEY,
    generation INTEGER NOT NULL,
    id BLOB NOT NULL REFERENCES copy_out_recovery(id),
    publication BLOB CHECK(length(publication)=32),
    materialized BLOB CHECK(length(materialized)=32),
    FOREIGN KEY(plan,generation) REFERENCES copy_out_recovery_confirmation(plan,generation)
) STRICT;
CREATE TRIGGER copy_out_recovery_confirmation_scope BEFORE INSERT ON copy_out_recovery_confirmation
WHEN NOT EXISTS(SELECT 1 FROM copy_out_recovery r
                WHERE r.plan=NEW.plan AND r.generation=NEW.generation AND r.id=NEW.id)
  OR EXISTS(SELECT 1 FROM copy_out_recovery WHERE plan=NEW.plan AND generation>NEW.generation)
  OR EXISTS(SELECT 1 FROM copy_out_recovered WHERE plan=NEW.plan)
BEGIN SELECT RAISE(ABORT,'Recovery needs its latest exact intent'); END;
"""

_FINISH = """
CREATE VIEW copy_out_active_pause AS
    SELECT plan,'publication' AS phase FROM copy_out_publication_pause
    UNION ALL SELECT plan,'materialization' FROM copy_out_materialization_pause
    UNION ALL SELECT plan,'result' FROM copy_out_result_pause
    UNION ALL SELECT plan,'completion' FROM copy_out_completion_pause;

CREATE TRIGGER copy_out_recovery_scope BEFORE INSERT ON copy_out_recovery
WHEN NEW.generation<>coalesce(
        (SELECT max(generation) FROM copy_out_recovery WHERE plan=NEW.plan),0)+1
 OR NOT EXISTS(SELECT 1 FROM copy_out_active_pause WHERE plan=NEW.plan AND phase=NEW.phase)
BEGIN SELECT RAISE(ABORT,'Recovery needs an exact pause and next generation'); END;

CREATE TRIGGER copy_out_recovered_scope BEFORE INSERT ON copy_out_recovered
WHEN NOT EXISTS(
    SELECT 1 FROM copy_out_recovery r
    JOIN copy_out_recovery_confirmation c USING(plan,generation,id)
    JOIN copy_out_active_pause p USING(plan,phase)
    WHERE r.plan=NEW.plan AND r.generation=NEW.generation AND r.id=NEW.id
      AND NOT EXISTS(SELECT 1 FROM copy_out_recovery
                     WHERE plan=NEW.plan AND generation>NEW.generation)
      AND (NEW.publication IS NOT NULL)=(r.phase='publication')
      AND (NEW.materialized IS NOT NULL)=(r.phase IN ('publication','materialization'))
)
BEGIN SELECT RAISE(ABORT,'Recovered needs its exact confirmed paused generation'); END;

CREATE TRIGGER copy_out_recovered_result AFTER INSERT ON copy_out_recovered
BEGIN
    INSERT INTO copy_out_published
    SELECT NEW.plan,NEW.publication WHERE NEW.publication IS NOT NULL;
    INSERT INTO copy_out_materialized
    SELECT p.plan,p.evidence,c.target_state,NEW.materialized
      FROM copy_out_published p JOIN copy_out_plan c ON c.id=p.plan
      WHERE p.plan=NEW.plan AND NEW.materialized IS NOT NULL;
    INSERT INTO copy_out_result
    SELECT m.plan,m.evidence FROM copy_out_materialized m WHERE m.plan=NEW.plan
      AND NOT EXISTS(SELECT 1 FROM copy_out_result WHERE plan=NEW.plan);
    INSERT INTO copy_out_completed
    SELECT m.plan,m.evidence,a.operation,a.token,m.state
      FROM copy_out_materialized m JOIN copy_out_applying a USING(plan)
      WHERE m.plan=NEW.plan;
END;
"""


def _ddl() -> str:
    ddl = copy_out_cleanup_schema.DDL.replace(
        f"'{copy_out_cleanup_schema.PROFILE}'", f"'{PROFILE}'"
    )
    views = []
    for phase, field in _PAUSES:
        table = f"copy_out_{phase}_pause"
        history = f'"{table}_history"'
        definition = f"CREATE TABLE {table}("
        guard = f"EXISTS(SELECT 1 FROM {table} WHERE plan=NEW.plan)"
        assert ddl.count(definition) == 1
        assert ddl.count(guard) == 1
        # Spell the final table and trigger references as SQLite's rename did.
        # Admission compares these catalog rows with existing Stores verbatim.
        ddl = ddl.replace(definition, f"CREATE TABLE {history}(")
        ddl = ddl.replace(f" ON {table}\n", f" ON {history}\n")
        ddl = ddl.replace(
            guard,
            f"""(EXISTS(SELECT 1 FROM {history} WHERE plan=NEW.plan) AND NOT EXISTS(
                SELECT 1 FROM copy_out_recovered d JOIN copy_out_recovery r USING(plan,generation,id)
                WHERE d.plan=NEW.plan AND r.phase='{phase}'))""",
        )
        views.append(f"""
CREATE VIEW {table} AS
    SELECT p.plan,p.{field} FROM {table}_history p
    WHERE NOT EXISTS(
        SELECT 1 FROM copy_out_recovered d JOIN copy_out_recovery r USING(plan,generation,id)
        WHERE d.plan=p.plan AND r.phase='{phase}'
    );
CREATE TRIGGER {table}_insert INSTEAD OF INSERT ON {table}
BEGIN INSERT INTO {table}_history VALUES(NEW.plan,NEW.{field}); END;
""")
    immutable = "".join(
        f"""
CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table}
BEGIN SELECT RAISE(ABORT,'immutable copy-out Recovery record'); END;
CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table}
BEGIN SELECT RAISE(ABORT,'retained copy-out Recovery record'); END;
"""
        for table in (
            "copy_out_recovery",
            "copy_out_recovery_confirmation",
            "copy_out_recovered",
        )
    )
    return ddl + _RECOVERY + "".join(views) + _FINISH + immutable


DDL = _ddl()


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
