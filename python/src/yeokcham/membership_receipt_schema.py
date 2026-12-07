"""Optional local ledger for verified membership delivery receipts."""

import sqlite3
from functools import lru_cache

from .object_files import StoreError
from .private_schema import schema_rows

Schema = tuple[tuple[str, str, str, str], ...]

_TABLE = "membership_receipt"
_ENTRIES: Schema = (
    (
        "table",
        _TABLE,
        _TABLE,
        """CREATE TABLE membership_receipt(
    policy BLOB NOT NULL REFERENCES workflow_policy(id),
    peer BLOB NOT NULL CHECK(length(peer)=32),
    wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 512),
    PRIMARY KEY(policy,peer)
) STRICT""",
    ),
    (
        "trigger",
        "membership_receipt_no_update",
        _TABLE,
        """CREATE TRIGGER membership_receipt_no_update BEFORE UPDATE ON membership_receipt
BEGIN SELECT RAISE(ABORT,'immutable membership receipt'); END""",
    ),
    (
        "trigger",
        "membership_receipt_no_delete",
        _TABLE,
        """CREATE TRIGGER membership_receipt_no_delete BEFORE DELETE ON membership_receipt
BEGIN SELECT RAISE(ABORT,'retained membership receipt'); END""",
    ),
)


@lru_cache(maxsize=16)
def base_schema(rows: Schema) -> Schema:
    if all(entry in rows for entry in _ENTRIES):
        return tuple(entry for entry in rows if entry not in _ENTRIES)
    return rows


def present(db: sqlite3.Connection) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='membership_receipt'"
        ).fetchone()
        is not None
    )


def install(db: sqlite3.Connection) -> None:
    if present(db):
        return
    rows = tuple(schema_rows(db))
    for _, _, _, sql in _ENTRIES:
        db.execute(sql)
    if base_schema(tuple(schema_rows(db))) != rows:
        raise StoreError("InvalidStore", "membership receipt schema extension differs")
