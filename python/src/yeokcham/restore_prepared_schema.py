"""Fresh attached profile with immutable stage and exclusive Prepared ownership."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_retention_schema
from .private_schema import schema_rows

PROFILE = "attached-prepared-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-prepared-v1\n"

_PREPARED = """
CREATE TABLE restore_staged(
    operation BLOB PRIMARY KEY REFERENCES restore_operation(id),
    id BLOB NOT NULL UNIQUE CHECK(length(id)=32),
    capture_key BLOB NOT NULL,
    serial INTEGER NOT NULL,
    generation BLOB NOT NULL CHECK(length(generation) BETWEEN 1 AND 256),
    observation BLOB NOT NULL CHECK(length(observation) BETWEEN 1 AND 8388608),
    actions BLOB NOT NULL CHECK(length(actions) BETWEEN 1 AND 8388608),
    plan BLOB NOT NULL CHECK(length(plan) BETWEEN 1 AND 8388608),
    FOREIGN KEY(operation,capture_key) REFERENCES restore_retention(operation,key),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
) STRICT;
CREATE TABLE restore_prepared(
    operation BLOB PRIMARY KEY REFERENCES restore_staged(operation),
    space BLOB NOT NULL UNIQUE REFERENCES space(id),
    plan BLOB NOT NULL REFERENCES restore_staged(id),
    serial INTEGER NOT NULL CHECK(serial>0),
    reserved_seq INTEGER CHECK(reserved_seq BETWEEN 0 AND 9223372036854775806),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE TRIGGER restore_staged_scope BEFORE INSERT ON restore_staged
WHEN NOT EXISTS(
    SELECT 1 FROM restore_operation o JOIN restore_plan_intent p ON p.id=o.intent
    JOIN space w ON w.id=p.space
    JOIN restore_retention r ON r.operation=o.id AND r.key=NEW.capture_key
    JOIN restore_operation_event e ON e.operation=o.id AND e.serial=NEW.serial
    WHERE o.id=NEW.operation AND r.serial=NEW.serial AND e.phase='pending-preparation'
      AND e.serial=(SELECT max(x.serial) FROM restore_operation_event x WHERE x.operation=o.id)
      AND w.version=p.expected_version AND w.cursor=p.source_seq AND w.next_seq IS p.expected_next
      AND NOT EXISTS(SELECT 1 FROM restore_prepared owner WHERE owner.space=w.id)
)
BEGIN SELECT RAISE(ABORT,'staging needs exact pending owner, checkpoint and Space'); END;
CREATE TRIGGER restore_prepared_scope BEFORE INSERT ON restore_prepared
WHEN NOT EXISTS(
    SELECT 1 FROM restore_staged s JOIN restore_operation o ON o.id=s.operation
    JOIN restore_plan_intent p ON p.id=o.intent JOIN space w ON w.id=p.space
    JOIN restore_retention r ON r.operation=o.id AND r.key=s.capture_key
    JOIN restore_operation_event e ON e.operation=o.id AND e.serial=NEW.serial-1
    WHERE o.id=NEW.operation AND s.id=NEW.plan AND w.id=NEW.space
      AND e.phase='pending-preparation' AND s.serial<=e.serial
      AND e.serial=(SELECT max(x.serial) FROM restore_operation_event x WHERE x.operation=o.id)
      AND w.version=p.expected_version AND w.version<9223372036854775807
      AND w.cursor=p.source_seq AND w.next_seq IS p.expected_next
      AND (
        (r.working=r.baseline AND NEW.reserved_seq IS NULL)
        OR (r.working!=r.baseline AND w.next_seq IS NOT NULL AND NEW.reserved_seq=w.next_seq)
      )
)
BEGIN SELECT RAISE(ABORT,'Prepared needs exact staged owner, progress and reservation'); END;
CREATE TRIGGER restore_prepared_reserve AFTER INSERT ON restore_prepared
WHEN NEW.reserved_seq IS NOT NULL
BEGIN UPDATE space SET next_seq=CASE NEW.reserved_seq
    WHEN 9223372036854775806 THEN NULL ELSE NEW.reserved_seq+1 END WHERE id=NEW.space; END;
CREATE TRIGGER restore_staged_no_update BEFORE UPDATE ON restore_staged
BEGIN SELECT RAISE(ABORT,'immutable staged Plan'); END;
CREATE TRIGGER restore_staged_no_delete BEFORE DELETE ON restore_staged
BEGIN SELECT RAISE(ABORT,'retained staged Plan'); END;
CREATE TRIGGER restore_prepared_no_update BEFORE UPDATE ON restore_prepared
BEGIN SELECT RAISE(ABORT,'immutable Prepared owner'); END;
CREATE TRIGGER restore_prepared_no_delete BEFORE DELETE ON restore_prepared
BEGIN SELECT RAISE(ABORT,'retained Prepared owner'); END;
DROP TRIGGER restore_operation_next_event;
CREATE TRIGGER restore_operation_next_event BEFORE INSERT ON restore_operation_event
WHEN NEW.serial>0 AND NOT EXISTS(
    SELECT 1 FROM restore_operation_event previous
    WHERE previous.operation=NEW.operation AND previous.serial=NEW.serial-1
      AND (previous.phase='pending-preparation'
           OR (NEW.action='retry' AND previous.phase='paused'))
      AND ((NEW.action='prepare')=EXISTS(
          SELECT 1 FROM restore_prepared r WHERE r.operation=NEW.operation AND r.serial=NEW.serial))
)
BEGIN SELECT RAISE(ABORT,'restore operation event needs its exact predecessor and owner'); END;
CREATE TRIGGER prepared_save_admit BEFORE INSERT ON save_request
WHEN EXISTS(SELECT 1 FROM restore_prepared WHERE space=NEW.space)
BEGIN SELECT RAISE(ABORT,'Prepared restore owns Space'); END;
CREATE TRIGGER prepared_save_complete BEFORE UPDATE ON save_request
WHEN EXISTS(SELECT 1 FROM restore_prepared WHERE space=NEW.space)
BEGIN SELECT RAISE(ABORT,'Prepared restore owns Space'); END;
DROP TRIGGER space_advance;
CREATE TRIGGER space_advance BEFORE UPDATE ON space
WHEN NEW.id IS NOT OLD.id OR OLD.next_seq IS NULL
 OR NEW.next_seq IS NOT (CASE OLD.next_seq WHEN 9223372036854775806 THEN NULL ELSE OLD.next_seq+1 END)
 OR NOT (
    (NEW.version=OLD.version AND NEW.cursor IS OLD.cursor AND EXISTS(
        SELECT 1 FROM restore_prepared r WHERE r.space=OLD.id AND r.reserved_seq=OLD.next_seq))
    OR
    (OLD.version<9223372036854775807 AND NEW.version=OLD.version+1 AND NEW.cursor IS OLD.next_seq
     AND EXISTS(SELECT 1 FROM save s JOIN save_request q USING(space,key)
         WHERE s.space=OLD.id AND s.seq=NEW.cursor AND s.parent IS OLD.cursor
         AND q.state='completed' AND q.changed=1 AND q.result_seq=s.seq
         AND q.expected_version=OLD.version AND q.result_version=NEW.version))
 )
BEGIN SELECT RAISE(ABORT,'Space advance needs exact Save or safety reservation'); END;
"""

DDL = (
    restore_retention_schema.DDL.replace(
        f"'{restore_retention_schema.PROFILE}'", f"'{PROFILE}'"
    ).replace(
        "WHEN 'start' THEN serial=0",
        "WHEN 'prepare' THEN serial>0 AND phase='prepared' AND reason IS NULL\n"
        "        WHEN 'start' THEN serial=0",
        1,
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
