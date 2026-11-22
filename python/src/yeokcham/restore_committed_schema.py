"""Fresh profile for atomic history publication from Materialized."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_materialized_schema
from .private_schema import schema_rows

PROFILE = "attached-committed-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-committed-v1\n"

_RESULT = """
CREATE TABLE restore_committed(
    operation BLOB PRIMARY KEY REFERENCES restore_materialized(operation),
    serial INTEGER NOT NULL CHECK(serial>0),
    proof BLOB NOT NULL REFERENCES restore_materialized(digest),
    space BLOB NOT NULL,
    key BLOB NOT NULL,
    target_seq INTEGER NOT NULL,
    target_state BLOB NOT NULL,
    safety_seq INTEGER,
    version INTEGER NOT NULL CHECK(version>0),
    UNIQUE(space,key),
    FOREIGN KEY(space,key) REFERENCES restore_plan_intent(space,key),
    FOREIGN KEY(space,target_seq,target_state) REFERENCES save(space,seq,snapshot),
    FOREIGN KEY(space,safety_seq) REFERENCES save(space,seq) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE VIEW restore_commit_context AS
    SELECT m.operation,m.digest AS proof,p.space,i.key,i.source_seq,i.expected_version,
           i.target_seq,i.target_state,p.reserved_seq AS safety_seq,r.working AS safety_state,
           CASE WHEN p.reserved_seq IS NULL THEN i.expected_next
                WHEN p.reserved_seq=9223372036854775806 THEN NULL
                ELSE p.reserved_seq+1 END AS next_seq
    FROM restore_materialized m JOIN restore_prepared p USING(operation)
    JOIN restore_staged s USING(operation)
    JOIN restore_operation o ON o.id=m.operation
    JOIN restore_plan_intent i ON i.id=o.intent
    JOIN restore_retention r ON r.operation=s.operation AND r.key=s.capture_key
    WHERE m.plan=p.plan AND m.plan=s.id AND m.state=i.target_state AND p.space=i.space;
CREATE TRIGGER restore_committed_scope BEFORE INSERT ON restore_committed
WHEN NOT EXISTS(
    SELECT 1 FROM restore_commit_context c JOIN space w ON w.id=c.space
    JOIN restore_operation_event e ON e.operation=c.operation AND e.serial=NEW.serial-1
    WHERE c.operation=NEW.operation AND c.proof=NEW.proof AND c.space=NEW.space AND c.key=NEW.key
      AND c.target_seq=NEW.target_seq AND c.target_state=NEW.target_state
      AND c.safety_seq IS NEW.safety_seq AND NEW.version=c.expected_version+1
      AND w.version=c.expected_version AND w.cursor=c.source_seq AND w.next_seq IS c.next_seq
      AND e.phase='materialized' AND e.serial=(
          SELECT max(x.serial) FROM restore_operation_event x WHERE x.operation=c.operation)
)
BEGIN SELECT RAISE(ABORT,'Committed needs its exact Materialized proof and Space preimage'); END;
CREATE TRIGGER restore_committed_switch AFTER INSERT ON restore_committed
BEGIN
    INSERT INTO save(space,seq,parent,snapshot,restore_operation)
        SELECT NEW.space,NEW.safety_seq,c.source_seq,c.safety_state,NEW.operation
        FROM restore_commit_context c
        WHERE c.operation=NEW.operation AND NEW.safety_seq IS NOT NULL;
    UPDATE space SET version=NEW.version,cursor=NEW.target_seq WHERE id=NEW.space;
END;
CREATE TRIGGER restore_committed_no_update BEFORE UPDATE ON restore_committed
BEGIN SELECT RAISE(ABORT,'immutable restore result'); END;
CREATE TRIGGER restore_committed_no_delete BEFORE DELETE ON restore_committed
BEGIN SELECT RAISE(ABORT,'retained restore result'); END;

DROP TRIGGER save_insert;
CREATE TRIGGER save_insert BEFORE INSERT ON save
WHEN NOT EXISTS(SELECT 1 FROM save_request q JOIN space w ON w.id=q.space
 WHERE q.space=NEW.space AND q.key=NEW.key AND q.state='completed' AND q.changed=1
 AND q.parent IS NEW.parent AND q.result_seq=NEW.seq AND q.snapshot=NEW.snapshot
 AND w.cursor IS NEW.parent AND w.next_seq=NEW.seq AND q.expected_version=w.version)
 AND NOT EXISTS(
    SELECT 1 FROM restore_committed r JOIN restore_commit_context c USING(operation)
    WHERE r.operation=NEW.restore_operation AND r.space=NEW.space AND r.safety_seq=NEW.seq
      AND c.source_seq=NEW.parent AND c.safety_state=NEW.snapshot AND NEW.key IS NULL
 )
BEGIN SELECT RAISE(ABORT,'Save requires its exact request or consumed restore reservation'); END;

DROP TRIGGER space_advance;
CREATE TRIGGER space_advance BEFORE UPDATE ON space
WHEN NEW.id IS NOT OLD.id OR NOT (
    (OLD.next_seq IS NOT NULL
     AND NEW.next_seq IS (CASE OLD.next_seq WHEN 9223372036854775806 THEN NULL ELSE OLD.next_seq+1 END)
     AND (
        (NEW.version=OLD.version AND NEW.cursor IS OLD.cursor AND EXISTS(
            SELECT 1 FROM restore_prepared r WHERE r.space=OLD.id AND r.reserved_seq=OLD.next_seq))
        OR
        (OLD.version<9223372036854775807 AND NEW.version=OLD.version+1 AND NEW.cursor IS OLD.next_seq
         AND EXISTS(SELECT 1 FROM save s JOIN save_request q USING(space,key)
             WHERE s.space=OLD.id AND s.seq=NEW.cursor AND s.parent IS OLD.cursor
             AND q.state='completed' AND q.changed=1 AND q.result_seq=s.seq
             AND q.expected_version=OLD.version AND q.result_version=NEW.version))
     ))
    OR
    (NEW.next_seq IS OLD.next_seq AND EXISTS(
        SELECT 1 FROM restore_committed r JOIN restore_commit_context c USING(operation)
        WHERE r.space=OLD.id AND c.expected_version=OLD.version
          AND c.source_seq IS OLD.cursor AND c.next_seq IS OLD.next_seq
          AND r.target_seq IS NEW.cursor AND r.version=NEW.version))
)
BEGIN SELECT RAISE(ABORT,'Space advance needs exact Save, reservation or restore result'); END;
"""

DDL = (
    restore_materialized_schema.DDL.replace(
        f"'{restore_materialized_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        "    key BLOB NOT NULL,\n    PRIMARY KEY(space,seq),",
        "    key BLOB,\n"
        "    restore_operation BLOB UNIQUE REFERENCES restore_committed(operation),\n"
        "    CHECK((key IS NULL) != (restore_operation IS NULL)),\n"
        "    PRIMARY KEY(space,seq),",
        1,
    )
    .replace(
        "INSERT INTO save VALUES(NEW.space,NEW.result_seq,NEW.parent,NEW.snapshot,NEW.key)",
        "INSERT INTO save(space,seq,parent,snapshot,key) "
        "VALUES(NEW.space,NEW.result_seq,NEW.parent,NEW.snapshot,NEW.key)",
        1,
    )
    .replace(
        "CREATE TRIGGER save_advance AFTER INSERT ON save",
        "CREATE TRIGGER save_advance AFTER INSERT ON save WHEN NEW.key IS NOT NULL",
        1,
    )
    .replace(
        "WHEN 'start' THEN serial=0",
        "WHEN 'commit' THEN serial>0 AND phase='committed' AND reason IS NULL\n"
        "        WHEN 'commit-resume' THEN serial>0 AND phase='materialized' AND reason IS NULL\n"
        "        WHEN 'commit-pause' THEN serial>0 AND phase='paused' AND reason IS NOT NULL "
        "AND reason IN ('evidence-unavailable','durability-unverified','space-changed')\n"
        "        WHEN 'start' THEN serial=0",
        1,
    )
    .replace(
        "previous.action NOT IN ('apply-pause','materialize-pause')",
        "previous.action NOT IN ('apply-pause','materialize-pause','commit-pause')",
        1,
    )
    .replace(
        "OR (previous.action='materialize-pause' AND NEW.action='materialize-resume')",
        "OR (previous.action='materialize-pause' AND NEW.action='materialize-resume')\n"
        "        OR (previous.phase='materialized' AND NEW.action IN ('commit','commit-pause'))\n"
        "        OR (previous.action='commit-pause' AND NEW.action='commit-resume')",
        1,
    )
    .replace(
        "      AND ((NEW.action='materialize')=EXISTS(",
        """      AND ((NEW.action='commit')=EXISTS(
          SELECT 1 FROM restore_committed r WHERE r.operation=NEW.operation AND r.serial=NEW.serial))
      AND ((NEW.action='materialize')=EXISTS(""",
        1,
    )
    + _RESULT
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
