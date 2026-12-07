"""Durable local records for backup dependencies and replacement receipts."""

import sqlite3
from functools import lru_cache

from .errors import Code, ContentError, require
from .object_files import StoreError
from .private_schema import schema_rows

Schema = tuple[tuple[str, str, str, str], ...]

# These records use stable archive generations. The archive limit migration
# rebuilds the receipt tables, so the insert guards protect references without
# obstructing that migration.
_ENTRIES: Schema = (
    (
        "table",
        "archive_dependency",
        "archive_dependency",
        """CREATE TABLE archive_dependency(
    generation INTEGER PRIMARY KEY CHECK(generation>=0),
    base BLOB CHECK(base IS NULL OR length(base)=32)
) STRICT""",
    ),
    (
        "table",
        "archive_retirement",
        "archive_retirement",
        """CREATE TABLE archive_retirement(
    generation INTEGER PRIMARY KEY CHECK(generation>=0),
    replacement INTEGER NOT NULL CHECK(replacement>generation)
) STRICT""",
    ),
    (
        "trigger",
        "archive_dependency_scope",
        "archive_dependency",
        """CREATE TRIGGER archive_dependency_scope BEFORE INSERT ON archive_dependency
WHEN NOT EXISTS(SELECT 1 FROM archive_request WHERE generation=NEW.generation)
BEGIN SELECT RAISE(ABORT,'archive dependency lacks its request'); END""",
    ),
    (
        "trigger",
        "archive_retirement_scope",
        "archive_retirement",
        """CREATE TRIGGER archive_retirement_scope BEFORE INSERT ON archive_retirement
WHEN NOT EXISTS(SELECT 1 FROM archive_receipt WHERE generation=NEW.generation)
  OR NOT EXISTS(SELECT 1 FROM archive_receipt WHERE generation=NEW.replacement)
BEGIN SELECT RAISE(ABORT,'archive retirement lacks its verified receipts'); END""",
    ),
    *(
        (
            "trigger",
            f"{table}_no_{operation.lower()}",
            table,
            (
                f"CREATE TRIGGER {table}_no_{operation.lower()} BEFORE {operation} ON {table}\n"
                "BEGIN SELECT RAISE(ABORT,'immutable archive maintenance fact'); END"
            ),
        )
        for table in ("archive_dependency", "archive_retirement")
        for operation in ("UPDATE", "DELETE")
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
            "SELECT 1 FROM sqlite_schema WHERE name='archive_dependency'"
        ).fetchone()
        is not None
    )


def _install(db: sqlite3.Connection) -> None:
    if present(db):
        return
    before = tuple(schema_rows(db))
    for _, _, _, sql in _ENTRIES:
        db.execute(sql)
    if base_schema(tuple(schema_rows(db))) != before:
        raise StoreError("InvalidStore", "archive maintenance schema differs")


def active_receipts(db: sqlite3.Connection) -> str:
    """Return the admitted SQL relation for locally active receipts."""
    if not present(db):
        return "archive_receipt"
    return """(SELECT c.* FROM archive_receipt c
               WHERE NOT EXISTS(SELECT 1 FROM archive_retirement t
                                 WHERE t.generation=c.generation))"""


def relations(db: sqlite3.Connection) -> tuple[str, str]:
    if present(db):
        return "archive_dependency", "archive_retirement"
    return (
        "(SELECT NULL AS generation, NULL AS base WHERE false)",
        "(SELECT NULL AS generation, NULL AS replacement WHERE false)",
    )


def replacement_for(db: sqlite3.Connection, generation: int) -> int | None:
    if not present(db):
        return None
    row = db.execute(
        "SELECT replacement FROM archive_retirement WHERE generation=?", (generation,)
    ).fetchone()
    return None if row is None else int(row[0])


def require_active(db: sqlite3.Connection, generation: int) -> None:
    require(
        replacement_for(db, generation) is None,
        Code.UNAVAILABLE,
        "Backup was retired locally. Use an active verified archive.",
    )


def check_dependency(
    db: sqlite3.Connection, generation: int, base: bytes | None
) -> bool:
    if not present(db):
        return False
    row = db.execute(
        "SELECT base FROM archive_dependency WHERE generation=?", (generation,)
    ).fetchone()
    if row is not None and row != (base,):
        raise StoreError("RequestMismatch", "original backup base manifest required")
    return row is not None


def remember_dependency(
    db: sqlite3.Connection, generation: int, base: bytes | None
) -> bool:
    if check_dependency(db, generation, base):
        return False
    _install(db)
    db.execute("INSERT INTO archive_dependency VALUES(?,?)", (generation, base))
    return True


def check_retirement(
    db: sqlite3.Connection, generation: int, manifest: bytes, replacement: int
) -> bool:
    existing = replacement_for(db, generation)
    if existing is not None:
        if existing != replacement:
            raise StoreError("RequestMismatch", "original replacement archive required")
        return False
    require(
        replacement > generation,
        Code.INVALID_CONTENT,
        "Create a newer full archive before retiring this one.",
    )
    require_active(db, replacement)
    dependencies, retirements = relations(db)
    blocker = db.execute(
        f"""SELECT r.generation, d.generation IS NULL, c.generation IS NOT NULL
             FROM archive_request r LEFT JOIN archive_receipt c USING(generation)
              LEFT JOIN {dependencies} d USING(generation)
              LEFT JOIN {retirements} t USING(generation)
            WHERE r.generation NOT IN (?,?) AND t.generation IS NULL
              AND (d.generation IS NULL OR d.base=?)
            ORDER BY d.generation IS NULL, r.generation LIMIT 1""",
        (generation, replacement, manifest),
    ).fetchone()
    if blocker is not None:
        number, unknown, verified = blocker
        if unknown:
            raise ContentError(
                Code.UNAVAILABLE,
                f"Backup request #{number} has an unknown dependency. "
                "Resume it or use backup track with its verified archive and pins.",
            )
        raise ContentError(
            Code.UNAVAILABLE,
            f"Backup request #{number} still needs this full archive. "
            + (
                "Retire its verified incremental archive first."
                if verified
                else "Complete the request and retire its incremental archive first."
            ),
        )
    loses_save = db.execute(
        """SELECT 1 FROM archive_save_pin old WHERE old.generation=?
            AND NOT EXISTS(SELECT 1 FROM archive_save_pin new
                WHERE new.generation=?
                  AND (new.space,new.seq,new.snapshot)=(old.space,old.seq,old.snapshot))
            LIMIT 1""",
        (generation, replacement),
    ).fetchone()
    require(
        loses_save is None,
        Code.UNAVAILABLE,
        "Replacement archive does not cover every Save from the retired archive.",
    )
    return True


def retire(
    db: sqlite3.Connection, generation: int, manifest: bytes, replacement: int
) -> bool:
    if not check_retirement(db, generation, manifest, replacement):
        return False
    _install(db)
    db.execute("INSERT INTO archive_retirement VALUES(?,?)", (generation, replacement))
    return True
