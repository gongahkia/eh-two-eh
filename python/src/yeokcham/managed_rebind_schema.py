"""Fresh managed profile with immutable Btrfs enrollment and rebind receipts."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema, managed_capture_schema
from .private_schema import schema_rows

PROFILE = "attached-managed-rebind-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-managed-rebind-v1\n"
DDL = (
    managed_capture_schema.DDL.replace(
        f"'{managed_capture_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + """
CREATE TABLE rebind_enrollment(
    space BLOB PRIMARY KEY REFERENCES space(id),
    seal BLOB NOT NULL REFERENCES attachment_seal(id),
    filesystem BLOB NOT NULL CHECK(length(filesystem)=16),
    subvolume BLOB NOT NULL CHECK(length(subvolume)=16)
) STRICT;
CREATE TABLE rebind_plan(
    id BLOB PRIMARY KEY CHECK(length(id)=32),
    space BLOB NOT NULL REFERENCES rebind_enrollment(space),
    key BLOB NOT NULL CHECK(length(key) BETWEEN 1 AND 128),
    generation INTEGER NOT NULL CHECK(generation>=1),
    scope BLOB NOT NULL CHECK(length(scope) BETWEEN 28 AND 40),
    UNIQUE(space,key),
    UNIQUE(space,generation,id)
) STRICT;
CREATE TABLE rebind_activation(
    space BLOB NOT NULL,
    generation INTEGER NOT NULL CHECK(generation>=1),
    plan BLOB NOT NULL UNIQUE,
    PRIMARY KEY(space,generation),
    FOREIGN KEY(space,generation,plan) REFERENCES rebind_plan(space,generation,id)
) STRICT;
CREATE TRIGGER rebind_enrollment_scope BEFORE INSERT ON rebind_enrollment
WHEN NOT EXISTS(SELECT 1 FROM attachment_active a JOIN attachment_claim c ON c.id=a.claim
                WHERE c.space=NEW.space AND a.seal=NEW.seal)
BEGIN SELECT RAISE(ABORT,'rebind enrollment needs active original attachment'); END;
CREATE TRIGGER rebind_activation_next BEFORE INSERT ON rebind_activation
WHEN NEW.generation != 1+coalesce((SELECT max(generation) FROM rebind_activation
                                  WHERE space=NEW.space),0)
  OR EXISTS(SELECT 1 FROM restore_active_owner WHERE space=NEW.space)
BEGIN SELECT RAISE(ABORT,'rebind needs exact successor and an unowned Space'); END;
"""
    + "".join(
        f"""CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table}
BEGIN SELECT RAISE(ABORT,'immutable rebind fact'); END;
"""
        for table in ("rebind_enrollment", "rebind_plan", "rebind_activation")
        for action in ("UPDATE", "DELETE")
    )
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
