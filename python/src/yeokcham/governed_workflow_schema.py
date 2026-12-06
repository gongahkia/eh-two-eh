"""Peer graph storage with immutable required-review acceptance evidence."""

import sqlite3
from contextlib import closing
from functools import cache

from . import reference_peer_schema, review_composed_schema
from .private_schema import schema_rows

PROFILE = "attached-governed-workflow-v1"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-governed-workflow-v1\n"
DDL = (
    review_composed_schema.DDL.replace(
        f"'{review_composed_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + reference_peer_schema.PEERS
    + """
CREATE TABLE workflow_review_receipt(
    record BLOB PRIMARY KEY REFERENCES workflow_basis(record),
    proof BLOB NOT NULL CHECK(length(proof) BETWEEN 1 AND 4194304)
) STRICT;
CREATE TRIGGER workflow_review_receipt_no_update BEFORE UPDATE ON workflow_review_receipt
BEGIN SELECT RAISE(ABORT,'immutable acceptance review proof'); END;
CREATE TRIGGER workflow_review_receipt_no_delete BEFORE DELETE ON workflow_review_receipt
BEGIN SELECT RAISE(ABORT,'immutable acceptance review proof'); END;
CREATE TRIGGER workflow_advance_has_review BEFORE UPDATE ON workflow_branch
WHEN NOT EXISTS(SELECT 1 FROM workflow_review_receipt WHERE record=NEW.current)
BEGIN SELECT RAISE(ABORT,'accepted record needs an exact review receipt'); END;
CREATE TRIGGER workflow_clone_has_review BEFORE INSERT ON workflow_branch
WHEN NEW.current!=NEW.genesis AND NOT EXISTS(SELECT 1 FROM workflow_review_receipt WHERE record=NEW.current)
BEGIN SELECT RAISE(ABORT,'cloned record needs an exact review receipt'); END;
"""
)


# An archived restore Save keeps its manifest and original operation identity
# as provenance, without carrying a native restore or attachment into the Store.
PORTABLE_DDL = (
    DDL.replace(
        "    safety_role TEXT CHECK(safety_role IN ('safety','recovery')),",
        "    safety_role TEXT CHECK(safety_role IN ('safety','recovery')),\n"
        "    archive_origin BLOB CHECK(length(archive_origin)=48),",
        1,
    ).replace(
        "(keep_operation IS NOT NULL)+(safety_operation IS NOT NULL)=1)",
        "(keep_operation IS NOT NULL)+(safety_operation IS NOT NULL)"
        "+(archive_origin IS NOT NULL)=1)",
        1,
    )
    + """
CREATE TABLE archive_install(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    manifest BLOB NOT NULL CHECK(length(manifest)=32)
) STRICT;
CREATE TRIGGER archive_install_no_update BEFORE UPDATE ON archive_install
BEGIN SELECT RAISE(ABORT,'immutable archive installation'); END;
CREATE TRIGGER archive_install_no_delete BEFORE DELETE ON archive_install
BEGIN SELECT RAISE(ABORT,'retained archive installation'); END;
"""
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    review_composed_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))


@cache
def portable_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db, ddl=PORTABLE_DDL)
        return tuple(schema_rows(db))
