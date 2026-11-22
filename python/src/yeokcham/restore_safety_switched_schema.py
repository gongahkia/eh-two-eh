"""Fresh profile for atomic Safety Save publication and cursor selection."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, restore_safety_materialized_schema
from .private_schema import schema_rows

PROFILE = "attached-restore-safety-switched-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-restore-safety-switched-v1\n"

_SWITCH = """
CREATE TABLE restore_safety_committed(
    operation BLOB PRIMARY KEY REFERENCES restore_safety_materialized(operation),
    generation INTEGER NOT NULL CHECK(generation>0),
    serial INTEGER NOT NULL CHECK(serial>0),
    proof BLOB NOT NULL REFERENCES restore_safety_materialized(digest),
    space BLOB NOT NULL,
    key BLOB NOT NULL,
    target_seq INTEGER NOT NULL,
    target_state BLOB NOT NULL,
    safety_seq INTEGER,
    recovery_seq INTEGER,
    recovery_state BLOB NOT NULL CHECK(length(recovery_state)=32),
    version INTEGER NOT NULL CHECK(version>0),
    UNIQUE(space,key),
    FOREIGN KEY(operation,generation) REFERENCES restore_safety_ready(operation,generation),
    FOREIGN KEY(space,key) REFERENCES restore_plan_intent(space,key),
    FOREIGN KEY(space,target_seq,target_state) REFERENCES save(space,seq,snapshot)
        DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY(space,safety_seq,target_state) REFERENCES save(space,seq,snapshot)
        DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY(space,recovery_seq,recovery_state) REFERENCES save(space,seq,snapshot)
        DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY(operation,serial) REFERENCES restore_operation_event(operation,serial)
        DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE VIEW restore_safety_commit_context AS
    SELECT m.operation,m.generation,m.serial AS materialized_serial,m.digest AS proof,
           p.space,i.key,i.source_seq,i.source_state,i.expected_version,
           m.state AS target_state,p.reserved_seq AS safety_seq,r.reserved_seq AS recovery_seq,
           r.observed AS recovery_state,a.next_seq
    FROM restore_safety_materialized m JOIN restore_prepared p USING(operation)
    JOIN restore_operation o ON o.id=m.operation
    JOIN restore_plan_intent i ON i.id=o.intent AND i.space=p.space
    JOIN restore_safety_ready r ON r.operation=m.operation AND r.generation=m.generation AND r.intent=m.intent
    JOIN restore_safety_allocator a ON a.operation=m.operation;
CREATE TRIGGER restore_safety_committed_scope BEFORE INSERT ON restore_safety_committed
WHEN NOT EXISTS(
    SELECT 1 FROM restore_safety_commit_context c JOIN space w ON w.id=c.space
    JOIN restore_active_owner p ON p.operation=c.operation AND p.space=c.space
    JOIN restore_operation_event e ON e.operation=c.operation AND e.serial=NEW.serial-1
    WHERE c.operation=NEW.operation AND c.generation=NEW.generation AND c.proof=NEW.proof
      AND c.space=NEW.space AND c.key=NEW.key AND c.target_state=NEW.target_state
      AND c.recovery_state=NEW.recovery_state AND c.safety_seq IS NEW.safety_seq
      AND c.recovery_seq IS NEW.recovery_seq AND w.cursor=c.source_seq
      AND w.version=c.expected_version AND w.version<9223372036854775807
      AND NEW.version=w.version+1 AND w.next_seq IS c.next_seq
      AND ((c.target_state=c.source_state AND c.safety_seq IS NULL AND NEW.target_seq=c.source_seq)
           OR (c.target_state!=c.source_state AND NEW.target_seq=c.safety_seq))
      AND ((c.recovery_state IN (c.target_state,c.source_state) AND NEW.recovery_seq IS NULL)
           OR (c.recovery_state NOT IN (c.target_state,c.source_state) AND NEW.recovery_seq IS NOT NULL))
      AND (NEW.recovery_seq IS NULL OR (NEW.recovery_seq!=NEW.target_seq AND
           (NEW.safety_seq IS NULL OR NEW.recovery_seq>NEW.safety_seq)))
      AND (e.action='recovery-safety-commit-resume'
           OR (e.action='recovery-safety-materialize' AND e.serial=c.materialized_serial))
      AND e.serial=(SELECT max(serial) FROM restore_operation_event WHERE operation=c.operation)
)
BEGIN SELECT RAISE(ABORT,'Safety Switched needs the exact Materialized proof, reservations and Space'); END;
CREATE TRIGGER restore_safety_committed_switch AFTER INSERT ON restore_safety_committed
BEGIN
    INSERT INTO save(space,seq,parent,snapshot,safety_operation,safety_role)
        SELECT NEW.space,NEW.safety_seq,source_seq,NEW.target_state,NEW.operation,'safety'
        FROM restore_safety_commit_context WHERE operation=NEW.operation AND NEW.safety_seq IS NOT NULL;
    INSERT INTO save(space,seq,parent,snapshot,safety_operation,safety_role)
        SELECT NEW.space,NEW.recovery_seq,source_seq,NEW.recovery_state,NEW.operation,'recovery'
        FROM restore_safety_commit_context WHERE operation=NEW.operation AND NEW.recovery_seq IS NOT NULL;
    UPDATE space SET version=NEW.version,cursor=NEW.target_seq WHERE id=NEW.space;
END;
CREATE TRIGGER restore_safety_committed_no_update BEFORE UPDATE ON restore_safety_committed
BEGIN SELECT RAISE(ABORT,'immutable Safety Switched receipt'); END;
CREATE TRIGGER restore_safety_committed_no_delete BEFORE DELETE ON restore_safety_committed
BEGIN SELECT RAISE(ABORT,'retained Safety Switched receipt'); END;
"""

DDL = (
    restore_safety_materialized_schema.DDL.replace(
        f"'{restore_safety_materialized_schema.PROFILE}'", f"'{PROFILE}'"
    )
    .replace(
        """    UNIQUE(keep_operation,keep_role),
    CHECK((key IS NOT NULL)+(restore_operation IS NOT NULL)+(keep_operation IS NOT NULL)=1),""",
        """    safety_operation BLOB REFERENCES restore_safety_committed(operation),
    safety_role TEXT CHECK(safety_role IN ('safety','recovery')),
    UNIQUE(keep_operation,keep_role),
    UNIQUE(safety_operation,safety_role),
    CHECK((safety_operation IS NULL)=(safety_role IS NULL)),
    CHECK((key IS NOT NULL)+(restore_operation IS NOT NULL)+(keep_operation IS NOT NULL)+(safety_operation IS NOT NULL)=1),""",
        1,
    )
    .replace(
        "BEGIN SELECT RAISE(ABORT,'Save requires its exact request or consumed restore reservation'); END;",
        """ AND NOT EXISTS(
    SELECT 1 FROM restore_safety_committed r JOIN restore_safety_commit_context c USING(operation)
    WHERE r.operation=NEW.safety_operation AND r.space=NEW.space AND c.source_seq=NEW.parent
      AND ((NEW.safety_role='safety' AND NEW.seq=r.safety_seq AND NEW.snapshot=r.target_state)
        OR (NEW.safety_role='recovery' AND NEW.seq=r.recovery_seq AND NEW.snapshot=r.recovery_state))
 )
BEGIN SELECT RAISE(ABORT,'Save requires its exact request or consumed restore reservation'); END;""",
        1,
    )
    .replace(
        "ELSE r.recovery_seq+1 END))\n)",
        """ELSE r.recovery_seq+1 END))
    OR
    (NEW.next_seq IS OLD.next_seq AND EXISTS(
        SELECT 1 FROM restore_safety_committed r JOIN restore_safety_commit_context c USING(operation)
        JOIN restore_active_owner p ON p.operation=r.operation AND p.space=r.space
        WHERE r.space=OLD.id AND c.expected_version=OLD.version AND c.source_seq=OLD.cursor
          AND c.next_seq IS OLD.next_seq AND r.target_seq=NEW.cursor AND r.version=NEW.version))
)""",
        1,
    )
    .replace(
        "WHEN 'start' THEN serial=0",
        """WHEN 'recovery-safety-commit' THEN serial>0 AND phase='committed' AND reason IS NULL
        WHEN 'recovery-safety-commit-resume' THEN serial>0 AND phase='materialized' AND reason IS NULL
        WHEN 'recovery-safety-commit-pause' THEN serial>0 AND phase='paused' AND reason IS NOT NULL
            AND reason IN ('evidence-unavailable','durability-unverified','space-changed')
        WHEN 'start' THEN serial=0""",
        1,
    )
    .replace(
        "'recovery-safety-materialize-pause') AND NEW.action='retry'",
        "'recovery-safety-materialize-pause','recovery-safety-commit-pause') AND NEW.action='retry'",
        1,
    )
    .replace(
        "OR (previous.phase='recovery'\n",
        """OR (previous.action IN ('recovery-safety-materialize','recovery-safety-commit-resume')
            AND NEW.action IN ('recovery-safety-commit','recovery-safety-commit-pause'))
        OR (previous.action='recovery-safety-commit-pause' AND NEW.action='recovery-safety-commit-resume')
        OR (previous.phase='recovery'
""",
        1,
    )
    .replace(
        "      AND ((NEW.action='recovery-safety-materialize')=EXISTS(",
        """      AND ((NEW.action='recovery-safety-commit')=EXISTS(
          SELECT 1 FROM restore_safety_committed r WHERE r.operation=NEW.operation AND r.serial=NEW.serial))
      AND (NEW.action NOT IN ('recovery-safety-commit-pause','recovery-safety-commit-resume')
           OR EXISTS(SELECT 1 FROM restore_safety_materialized m WHERE m.operation=NEW.operation
                     AND m.serial<=previous.serial))
      AND ((NEW.action='recovery-safety-materialize')=EXISTS(""",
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
