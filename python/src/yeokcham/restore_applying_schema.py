"""Fresh profile for durable confirmation and ordered native action evidence."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_prepared_schema
from .private_schema import schema_rows

PROFILE = "attached-applying-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-applying-v1\n"

_APPLY = """
CREATE TABLE restore_applying(
    operation BLOB PRIMARY KEY REFERENCES restore_prepared(operation),
    serial INTEGER NOT NULL CHECK(serial>0),
    confirmation BLOB NOT NULL CHECK(length(confirmation) BETWEEN 1 AND 256),
    actions INTEGER NOT NULL CHECK(actions BETWEEN 0 AND 8192),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE TABLE restore_applied_pair(
    operation BLOB NOT NULL REFERENCES restore_applying(operation),
    ordinal INTEGER NOT NULL CHECK(ordinal BETWEEN 0 AND 8191),
    serial INTEGER NOT NULL CHECK(serial>0),
    digest BLOB NOT NULL UNIQUE CHECK(length(digest)=32),
    state BLOB NOT NULL CHECK(length(state)=32),
    observation BLOB NOT NULL CHECK(length(observation)=32),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 2048),
    PRIMARY KEY(operation,ordinal),
    UNIQUE(operation,serial),
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE TRIGGER restore_applying_predecessor BEFORE INSERT ON restore_applying
WHEN NOT EXISTS(
    SELECT 1 FROM restore_prepared p JOIN restore_operation_event e USING(operation,serial)
    WHERE p.operation=NEW.operation AND p.serial=NEW.serial-1 AND e.phase='prepared'
      AND e.serial=(SELECT max(x.serial) FROM restore_operation_event x WHERE x.operation=p.operation)
)
BEGIN SELECT RAISE(ABORT,'Applying needs its exact Prepared event'); END;
CREATE TRIGGER restore_applied_pair_predecessor BEFORE INSERT ON restore_applied_pair
WHEN NOT EXISTS(
    SELECT 1 FROM restore_applying a JOIN restore_operation_event e ON e.operation=a.operation
    WHERE a.operation=NEW.operation AND NEW.ordinal<a.actions
      AND NEW.ordinal=coalesce((SELECT max(p.ordinal)+1 FROM restore_applied_pair p
                               WHERE p.operation=a.operation),0)
      AND e.phase='applying' AND e.serial=NEW.serial-1
      AND e.serial=(SELECT max(x.serial) FROM restore_operation_event x WHERE x.operation=a.operation)
)
BEGIN SELECT RAISE(ABORT,'post-pair needs its exact Applying serial and next ordinal'); END;
CREATE TRIGGER restore_applying_no_update BEFORE UPDATE ON restore_applying
BEGIN SELECT RAISE(ABORT,'immutable restore confirmation'); END;
CREATE TRIGGER restore_applying_no_delete BEFORE DELETE ON restore_applying
BEGIN SELECT RAISE(ABORT,'retained restore confirmation'); END;
CREATE TRIGGER restore_applied_pair_no_update BEFORE UPDATE ON restore_applied_pair
BEGIN SELECT RAISE(ABORT,'immutable restore post-pair'); END;
CREATE TRIGGER restore_applied_pair_no_delete BEFORE DELETE ON restore_applied_pair
BEGIN SELECT RAISE(ABORT,'retained restore post-pair'); END;
DROP TRIGGER restore_operation_next_event;
CREATE TRIGGER restore_operation_next_event BEFORE INSERT ON restore_operation_event
WHEN NEW.serial>0 AND NOT EXISTS(
    SELECT 1 FROM restore_operation_event previous
    WHERE previous.operation=NEW.operation AND previous.serial=NEW.serial-1
      AND (
        (previous.phase='pending-preparation' AND NEW.action IN ('pause','retry','prepare'))
        OR (previous.phase='paused' AND previous.action!='apply-pause' AND NEW.action='retry')
        OR (previous.phase='prepared' AND NEW.action='apply')
        OR (previous.phase='applying' AND NEW.action IN ('apply-ack','apply-pause'))
        OR (previous.action='apply-pause' AND NEW.action='apply-resume')
      )
      AND ((NEW.action='prepare')=EXISTS(
          SELECT 1 FROM restore_prepared r WHERE r.operation=NEW.operation AND r.serial=NEW.serial))
      AND ((NEW.action='apply')=EXISTS(
          SELECT 1 FROM restore_applying a WHERE a.operation=NEW.operation AND a.serial=NEW.serial))
      AND ((NEW.action='apply-ack')=EXISTS(
          SELECT 1 FROM restore_applied_pair p WHERE p.operation=NEW.operation AND p.serial=NEW.serial))
)
BEGIN SELECT RAISE(ABORT,'restore operation event needs its exact predecessor and authority'); END;
"""

DDL = (
    restore_prepared_schema.DDL.replace(
        f"'{restore_prepared_schema.PROFILE}'", f"'{PROFILE}'"
    ).replace(
        "WHEN 'start' THEN serial=0",
        "WHEN 'apply' THEN serial>0 AND phase='applying' AND reason IS NULL\n"
        "        WHEN 'apply-ack' THEN serial>0 AND phase='applying' AND reason IS NULL\n"
        "        WHEN 'apply-resume' THEN serial>0 AND phase='applying' AND reason IS NULL\n"
        "        WHEN 'apply-pause' THEN serial>0 AND phase='paused' AND reason IS NOT NULL "
        "AND reason IN ('pair-unverified','durability-unverified')\n"
        "        WHEN 'start' THEN serial=0",
        1,
    )
    + _APPLY
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
