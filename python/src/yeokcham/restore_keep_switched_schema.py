"""Fresh profile for atomic Keep current Save publication and selection."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_keep_current_schema
from .private_schema import schema_rows

PROFILE = "attached-keep-switched-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-keep-switched-v1\n"

_SWITCH = """
CREATE TABLE restore_keep_committed(
    operation BLOB PRIMARY KEY REFERENCES restore_keep_current(operation),
    generation INTEGER NOT NULL CHECK(generation>0),
    serial INTEGER NOT NULL CHECK(serial>0),
    proof BLOB NOT NULL REFERENCES restore_keep_current(digest),
    space BLOB NOT NULL,
    key BLOB NOT NULL,
    target_seq INTEGER NOT NULL,
    target_state BLOB NOT NULL,
    safety_seq INTEGER,
    recovery_seq INTEGER,
    version INTEGER NOT NULL CHECK(version>0),
    UNIQUE(space,key),
    FOREIGN KEY(operation,generation) REFERENCES restore_recovery_generation(operation,generation),
    FOREIGN KEY(space,key) REFERENCES restore_plan_intent(space,key),
    FOREIGN KEY(space,target_seq,target_state) REFERENCES save(space,seq,snapshot)
        DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY(space,safety_seq) REFERENCES save(space,seq) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE VIEW restore_keep_commit_context AS
    SELECT k.operation,k.generation,k.digest AS proof,k.state,p.space,i.key,i.source_seq,
           i.source_state,i.expected_version,p.reserved_seq AS safety_seq,r.working AS safety_state,
           CASE WHEN p.reserved_seq IS NULL THEN i.expected_next
                WHEN p.reserved_seq=9223372036854775806 THEN NULL
                ELSE p.reserved_seq+1 END AS prepared_next
    FROM restore_keep_current k JOIN restore_prepared p USING(operation)
    JOIN restore_staged s ON s.operation=k.operation AND s.id=p.plan
    JOIN restore_operation o ON o.id=k.operation
    JOIN restore_plan_intent i ON i.id=o.intent AND i.space=p.space
    JOIN restore_retention r ON r.operation=s.operation AND r.key=s.capture_key;
CREATE TRIGGER restore_keep_committed_scope BEFORE INSERT ON restore_keep_committed
WHEN NOT EXISTS(
    SELECT 1 FROM restore_keep_commit_context c JOIN space w ON w.id=c.space
    JOIN restore_active_owner p ON p.operation=c.operation
    JOIN restore_operation_event e ON e.operation=c.operation AND e.serial=NEW.serial-1
    WHERE c.operation=NEW.operation AND c.generation=NEW.generation AND c.proof=NEW.proof
      AND c.space=NEW.space AND c.key=NEW.key AND c.state=NEW.target_state
      AND c.safety_seq IS NEW.safety_seq AND w.version=c.expected_version
      AND w.version<9223372036854775807 AND NEW.version=w.version+1
      AND w.cursor=c.source_seq AND w.next_seq IS c.prepared_next
      AND (
        (c.state=c.source_state AND NEW.target_seq=c.source_seq AND NEW.recovery_seq IS NULL)
        OR (c.state!=c.source_state AND c.prepared_next IS NOT NULL
            AND NEW.recovery_seq=c.prepared_next AND NEW.target_seq=NEW.recovery_seq)
      )
      AND e.action IN ('recovery-materialize','recovery-commit-resume')
      AND e.serial=(SELECT max(x.serial) FROM restore_operation_event x WHERE x.operation=c.operation)
)
BEGIN SELECT RAISE(ABORT,'Keep current switch needs its exact confirmed State, reservation and Space'); END;
CREATE TRIGGER restore_keep_committed_switch AFTER INSERT ON restore_keep_committed
BEGIN
    UPDATE space SET next_seq=CASE NEW.recovery_seq WHEN 9223372036854775806 THEN NULL
                                                   ELSE NEW.recovery_seq+1 END
        WHERE id=NEW.space AND NEW.recovery_seq IS NOT NULL;
    INSERT INTO save(space,seq,parent,snapshot,keep_operation,keep_role)
        SELECT NEW.space,NEW.safety_seq,source_seq,safety_state,NEW.operation,'safety'
        FROM restore_keep_commit_context
        WHERE operation=NEW.operation AND NEW.safety_seq IS NOT NULL;
    INSERT INTO save(space,seq,parent,snapshot,keep_operation,keep_role)
        SELECT NEW.space,NEW.recovery_seq,source_seq,NEW.target_state,NEW.operation,'recovery'
        FROM restore_keep_commit_context
        WHERE operation=NEW.operation AND NEW.recovery_seq IS NOT NULL;
    UPDATE space SET version=NEW.version,cursor=NEW.target_seq WHERE id=NEW.space;
END;
CREATE TRIGGER restore_keep_committed_no_update BEFORE UPDATE ON restore_keep_committed
BEGIN SELECT RAISE(ABORT,'immutable Keep current switch'); END;
CREATE TRIGGER restore_keep_committed_no_delete BEFORE DELETE ON restore_keep_committed
BEGIN SELECT RAISE(ABORT,'retained Keep current switch'); END;
"""

DDL = (
    restore_keep_current_schema.DDL.replace(
        f"'{restore_keep_current_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        "    CHECK((key IS NULL) != (restore_operation IS NULL)),",
        "    keep_operation BLOB REFERENCES restore_keep_committed(operation),\n"
        "    keep_role TEXT CHECK(keep_role IN ('safety','recovery')),\n"
        "    UNIQUE(keep_operation,keep_role),\n"
        "    CHECK((key IS NOT NULL)+(restore_operation IS NOT NULL)+(keep_operation IS NOT NULL)=1),\n"
        "    CHECK((keep_operation IS NULL)=(keep_role IS NULL)),",
        1,
    )
    .replace(
        "BEGIN SELECT RAISE(ABORT,'Save requires its exact request or consumed restore reservation'); END;",
        """ AND NOT EXISTS(
    SELECT 1 FROM restore_keep_committed r JOIN restore_keep_commit_context c USING(operation)
    WHERE r.operation=NEW.keep_operation AND r.space=NEW.space AND c.source_seq=NEW.parent
      AND ((NEW.keep_role='safety' AND NEW.seq=r.safety_seq AND NEW.snapshot=c.safety_state)
        OR (NEW.keep_role='recovery' AND NEW.seq=r.recovery_seq AND NEW.snapshot=r.target_state))
 )
BEGIN SELECT RAISE(ABORT,'Save requires its exact request or consumed restore reservation'); END;""",
        1,
    )
    .replace(
        """(NEW.version=OLD.version AND NEW.cursor IS OLD.cursor AND EXISTS(
            SELECT 1 FROM restore_active_owner r WHERE r.space=OLD.id AND r.reserved_seq=OLD.next_seq))""",
        """(NEW.version=OLD.version AND NEW.cursor IS OLD.cursor AND (
            EXISTS(SELECT 1 FROM restore_active_owner r
                   WHERE r.space=OLD.id AND r.reserved_seq=OLD.next_seq)
            OR EXISTS(SELECT 1 FROM restore_keep_committed r
                      JOIN restore_keep_commit_context c USING(operation)
                      WHERE r.space=OLD.id AND r.recovery_seq=OLD.next_seq
                        AND c.expected_version=OLD.version AND c.source_seq=OLD.cursor)))""",
        1,
    )
    .replace(
        "AND r.target_seq IS NEW.cursor AND r.version=NEW.version))\n)",
        """AND r.target_seq IS NEW.cursor AND r.version=NEW.version))
    OR
    (NEW.next_seq IS OLD.next_seq AND EXISTS(
        SELECT 1 FROM restore_keep_committed r JOIN restore_keep_commit_context c USING(operation)
        WHERE r.space=OLD.id AND c.expected_version=OLD.version AND c.source_seq=OLD.cursor
          AND r.target_seq=NEW.cursor AND r.version=NEW.version
          AND OLD.next_seq IS CASE WHEN r.recovery_seq IS NULL THEN c.prepared_next
                                  WHEN r.recovery_seq=9223372036854775806 THEN NULL
                                  ELSE r.recovery_seq+1 END))
)""",
        1,
    )
    .replace(
        "WHEN 'start' THEN serial=0",
        "WHEN 'recovery-commit' THEN serial>0 AND phase='committed' AND reason IS NULL\n"
        "        WHEN 'recovery-commit-resume' THEN serial>0 AND phase='materialized' AND reason IS NULL\n"
        "        WHEN 'recovery-commit-pause' THEN serial>0 AND phase='paused' AND reason IS NOT NULL "
        "AND reason IN ('evidence-unavailable','durability-unverified','space-changed')\n"
        "        WHEN 'start' THEN serial=0",
        1,
    )
    .replace(
        "'recovery-materialize-pause') AND NEW.action='retry'",
        "'recovery-materialize-pause','recovery-commit-pause') AND NEW.action='retry'",
        1,
    )
    .replace(
        "OR (previous.phase='committed' AND NEW.action IN ('complete','complete-pause'))",
        """OR (previous.action IN ('commit','complete-resume') AND NEW.action IN ('complete','complete-pause'))
        OR (previous.action IN ('recovery-materialize','recovery-commit-resume')
            AND NEW.action IN ('recovery-commit','recovery-commit-pause'))
        OR (previous.action='recovery-commit-pause' AND NEW.action='recovery-commit-resume')""",
        1,
    )
    .replace(
        "      AND ((NEW.action='recovery-materialize')=EXISTS(",
        """      AND ((NEW.action='recovery-commit')=EXISTS(
          SELECT 1 FROM restore_keep_committed r WHERE r.operation=NEW.operation AND r.serial=NEW.serial))
      AND ((NEW.action='recovery-materialize')=EXISTS(""",
        1,
    )
    + _SWITCH
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
