"""Optional SQLite extension for scoped restore in existing attached Stores."""

import sqlite3
from functools import lru_cache

from . import restore_update_schema
from .errors import Code, ContentError
from .object_files import StoreError
from .private_schema import schema_rows

Schema = tuple[tuple[str, str, str, str], ...]

_SELECTION: Schema = (
    (
        "table",
        "restore_selection",
        "restore_selection",
        """CREATE TABLE restore_selection(
    intent BLOB PRIMARY KEY REFERENCES restore_plan_intent(id),
    paths BLOB NOT NULL CHECK(length(paths) BETWEEN 1 AND 65536)
) STRICT""",
    ),
    (
        "trigger",
        "restore_selection_no_delete",
        "restore_selection",
        """CREATE TRIGGER restore_selection_no_delete BEFORE DELETE ON restore_selection
BEGIN SELECT RAISE(ABORT,'retained restore selection'); END""",
    ),
    (
        "trigger",
        "restore_selection_no_update",
        "restore_selection",
        """CREATE TRIGGER restore_selection_no_update BEFORE UPDATE ON restore_selection
BEGIN SELECT RAISE(ABORT,'immutable restore selection'); END""",
    ),
    (
        "trigger",
        "restore_selection_scope",
        "restore_selection",
        """CREATE TRIGGER restore_selection_scope BEFORE INSERT ON restore_selection
WHEN NOT EXISTS(SELECT 1 FROM restore_plan_intent WHERE id=NEW.intent AND substr(wire,1,3)=x'8f0d03')
BEGIN SELECT RAISE(ABORT,'selection requires a version-three restore intent'); END""",
    ),
)
_CHANGES = {
    "restore_retention_scope": (
        (
            "p.target_state=NEW.target",
            "(p.target_state=NEW.target OR EXISTS(SELECT 1 FROM restore_selection s WHERE s.intent=p.id))",
        ),
    ),
    "restore_materialized_scope": (
        (
            "WHERE a.operation=NEW.operation AND p.plan=NEW.plan AND i.target_state=NEW.state",
            (
                "JOIN restore_staged s ON s.id=p.plan\n"
                "    JOIN restore_retention r ON r.operation=s.operation AND r.key=s.capture_key\n"
                "    WHERE a.operation=NEW.operation AND p.plan=NEW.plan AND r.target=NEW.state"
            ),
        ),
    ),
    "restore_commit_context": (
        (
            "i.target_seq,i.target_state,p.reserved_seq AS safety_seq",
            (
                "CASE WHEN x.intent IS NULL THEN i.target_seq ELSE i.source_seq END AS target_seq,\n"
                "           CASE WHEN x.intent IS NULL THEN i.target_state ELSE i.source_state END AS target_state,\n"
                "           p.reserved_seq AS safety_seq"
            ),
        ),
        (
            "WHERE m.plan=p.plan AND m.plan=s.id AND m.state=i.target_state",
            (
                "LEFT JOIN restore_selection x ON x.intent=i.id\n"
                "    WHERE m.plan=p.plan AND m.plan=s.id AND m.state=r.target"
            ),
        ),
    ),
}


def _updated(rows: Schema, *, reverse: bool = False) -> Schema | None:
    projected = []
    changed = set()
    for kind, name, table, original in rows:
        sql = original
        for before, after in _CHANGES.get(name, ()):
            old, new = (after, before) if reverse else (before, after)
            if sql.count(old) != 1:
                return None
            sql = sql.replace(old, new)
            changed.add(name)
        projected.append((kind, name, table, sql))
    return tuple(projected) if changed == _CHANGES.keys() else None


@lru_cache(maxsize=16)
def base_schema(rows: Schema) -> Schema:
    """Project a scoped schema to its predecessor for exact admission."""
    rows = restore_update_schema.base_schema(rows)
    if not all(item in rows for item in _SELECTION):
        return rows
    unextended = tuple(item for item in rows if item not in _SELECTION)
    previous = _updated(unextended, reverse=True)
    return (
        previous if previous is not None and _updated(previous) == unextended else rows
    )


def install(db: sqlite3.Connection) -> None:
    """Add the extension within the same transaction as the first intent."""
    rows = tuple(schema_rows(db))
    if base_schema(rows) != rows:
        return
    replacement = _updated(rows)
    if replacement is None:
        raise ContentError(
            Code.UNSUPPORTED, "this Store does not support scoped restore"
        )
    for _, _, _, sql in _SELECTION:
        db.execute(sql)
    for kind, name, _, sql in replacement:
        if name in _CHANGES:
            db.execute(f"DROP {kind} {name}")
            db.execute(sql)
    if base_schema(tuple(schema_rows(db))) != rows:
        raise StoreError("InvalidStore", "scoped restore schema extension differs")
