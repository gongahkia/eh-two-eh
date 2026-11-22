"""Exact schema allowlist for inspecting the M2.3B.2 reference profile."""

import sqlite3
from contextlib import closing
from functools import cache

from . import detached_schema
from .private_schema import schema_rows

PROFILE = "attached-reference-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-reference-v1\n"

_EXTENSION = """
CREATE TABLE attachment_claim(
  id BLOB PRIMARY KEY CHECK(length(id)=32),
  space BLOB NOT NULL UNIQUE REFERENCES space(id),
  request BLOB NOT NULL CHECK(length(request) BETWEEN 1 AND 128),
  token BLOB NOT NULL UNIQUE CHECK(length(token)=16),
  parent BLOB NOT NULL CHECK(length(parent) BETWEEN 1 AND 16384),
  stage_parent BLOB NOT NULL CHECK(length(stage_parent) BETWEEN 1 AND 16384),
  leaf BLOB NOT NULL CHECK(length(leaf) BETWEEN 1 AND 255),
  state BLOB NOT NULL CHECK(length(state)=32),
  wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 32768),
  UNIQUE(parent,leaf)
) STRICT;
CREATE TABLE attachment_seal(
  claim BLOB PRIMARY KEY REFERENCES attachment_claim(id),
  id BLOB NOT NULL UNIQUE CHECK(length(id)=32),
  root BLOB NOT NULL UNIQUE CHECK(length(root) BETWEEN 1 AND 256),
  meta BLOB NOT NULL UNIQUE CHECK(length(meta) BETWEEN 1 AND 256),
  marker_key BLOB NOT NULL UNIQUE CHECK(length(marker_key) BETWEEN 1 AND 256),
  marker BLOB NOT NULL CHECK(length(marker) BETWEEN 1 AND 192),
  UNIQUE(claim,id)
) STRICT;
CREATE TABLE attachment_active(
  claim BLOB PRIMARY KEY,
  seal BLOB NOT NULL,
  FOREIGN KEY(claim,seal) REFERENCES attachment_seal(claim,id)
) STRICT;
"""
_IMMUTABILITY = "".join(
    f"CREATE TRIGGER {table}_{verb.lower()} BEFORE {verb} ON {table} "
    "BEGIN SELECT RAISE(ABORT,'immutable attachment evidence'); END;\n"
    for table in ("attachment_claim", "attachment_seal", "attachment_active")
    for verb in ("UPDATE", "DELETE")
)
DDL = detached_schema.DDL.replace("'detached-pending-v1'", f"'{PROFILE}'") + (
    _EXTENSION + _IMMUTABILITY
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    detached_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        db.executescript(DDL)
        return tuple(schema_rows(db))
