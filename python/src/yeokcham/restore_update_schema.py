"""Optional governed Store extension for exact accepted checkout updates."""

import sqlite3
from functools import lru_cache

from .errors import Code, ContentError
from .object_files import StoreError
from .private_schema import schema_rows

type Schema = tuple[tuple[str, str, str, str], ...]

_TABLES: Schema = (
    (
        "table",
        "restore_update_intent",
        "restore_update_intent",
        """CREATE TABLE restore_update_intent(
    intent BLOB PRIMARY KEY REFERENCES restore_plan_intent(id),
    record BLOB NOT NULL REFERENCES workflow_basis(record),
    snapshot BLOB NOT NULL CHECK(length(snapshot)=32)
) STRICT""",
    ),
    (
        "table",
        "restore_update_result",
        "restore_update_result",
        """CREATE TABLE restore_update_result(
    operation BLOB PRIMARY KEY REFERENCES restore_completed(operation),
    space BLOB NOT NULL,
    save INTEGER NOT NULL,
    key BLOB NOT NULL CHECK(length(key) BETWEEN 1 AND 128),
    UNIQUE(space,save),
    FOREIGN KEY(space,save) REFERENCES save(space,seq) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY(space,key) REFERENCES save(space,key) DEFERRABLE INITIALLY DEFERRED
) STRICT""",
    ),
)

_TRIGGERS: Schema = (
    (
        "trigger",
        "restore_update_intent_scope",
        "restore_update_intent",
        """CREATE TRIGGER restore_update_intent_scope BEFORE INSERT ON restore_update_intent
WHEN NOT EXISTS(
    SELECT 1 FROM restore_plan_intent i JOIN workflow_basis b ON b.record=NEW.record
    WHERE i.id=NEW.intent AND substr(i.wire,1,3)=x'900d04'
      AND b.snapshot=NEW.snapshot AND i.target_seq=i.source_seq
)
BEGIN SELECT RAISE(ABORT,'checkout update requires its exact accepted record'); END""",
    ),
    (
        "trigger",
        "restore_update_result_scope",
        "restore_update_result",
        """CREATE TRIGGER restore_update_result_scope BEFORE INSERT ON restore_update_result
WHEN NOT EXISTS(
    SELECT 1 FROM restore_completed c JOIN restore_operation o ON o.id=c.operation
    JOIN restore_operation_event e ON e.operation=c.operation AND e.serial=c.serial
    JOIN restore_plan_intent i ON i.id=o.intent
    JOIN restore_update_intent u ON u.intent=i.id
    JOIN space w ON w.id=i.space
    WHERE c.operation=NEW.operation AND e.action='complete' AND i.space=NEW.space
      AND w.cursor=i.source_seq AND w.version=i.expected_version+1
      AND w.next_seq=i.expected_next AND w.next_seq=NEW.save
)
BEGIN SELECT RAISE(ABORT,'checkout update requires its completed exact Save'); END""",
    ),
    *(
        (
            "trigger",
            f"{table}_no_{verb.lower()}",
            table,
            (
                f"CREATE TRIGGER {table}_no_{verb.lower()} BEFORE {verb} ON {table}\n"
                "BEGIN SELECT RAISE(ABORT,'immutable checkout update'); END"
            ),
        )
        for table in ("restore_update_intent", "restore_update_result")
        for verb in ("UPDATE", "DELETE")
    ),
)
_MEMBERS = _TABLES + _TRIGGERS

_CHANGES = {
    "restore_retention_scope": (
        "(p.target_state=NEW.target OR EXISTS(SELECT 1 FROM restore_selection s WHERE s.intent=p.id))",
        """(
          (NOT EXISTS(SELECT 1 FROM restore_update_intent u WHERE u.intent=p.id) AND
           (p.target_state=NEW.target OR EXISTS(SELECT 1 FROM restore_selection s WHERE s.intent=p.id)))
          OR EXISTS(SELECT 1 FROM restore_update_intent u WHERE u.intent=p.id
                    AND u.snapshot=NEW.target AND NEW.working=NEW.baseline)
      )""",
    ),
    "request_complete": (
        """AND NOT EXISTS(
             SELECT 1 FROM save s WHERE s.space=w.id AND s.seq=w.cursor AND s.snapshot=OLD.snapshot)""",
        """AND (NOT EXISTS(
             SELECT 1 FROM save s WHERE s.space=w.id AND s.seq=w.cursor AND s.snapshot=OLD.snapshot)
           OR EXISTS(
             SELECT 1 FROM restore_update_result r
             JOIN restore_operation o ON o.id=r.operation
             JOIN restore_update_intent u ON u.intent=o.intent
             WHERE r.space=OLD.space AND r.key=OLD.key AND r.save=NEW.result_seq
               AND u.snapshot=OLD.snapshot))""",
    ),
}


def _updated(rows: Schema, *, reverse: bool = False) -> Schema | None:
    result = []
    changed = set()
    for kind, name, table, sql in rows:
        change = _CHANGES.get(name)
        if change is not None:
            previous, replacement = change[::-1] if reverse else change
            if sql.count(previous) != 1:
                return None
            sql = sql.replace(previous, replacement)
            changed.add(name)
        result.append((kind, name, table, sql))
    return tuple(result) if changed == _CHANGES.keys() else None


@lru_cache(maxsize=16)
def base_schema(rows: Schema) -> Schema:
    if not all(item in rows for item in _MEMBERS):
        return rows
    members_removed = tuple(item for item in rows if item not in _MEMBERS)
    previous = _updated(members_removed, reverse=True)
    return (
        previous
        if previous is not None and _updated(previous) == members_removed
        else rows
    )


def installed(db: sqlite3.Connection) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='restore_update_intent'"
        ).fetchone()
        is not None
    )


def install(db: sqlite3.Connection) -> None:
    from . import restore_selection_schema

    if installed(db):
        return
    restore_selection_schema.install(db)
    rows = tuple(schema_rows(db))
    replacement = _updated(rows)
    if replacement is None or not any(
        kind == "table" and name == "workflow_checkout" for kind, name, _, _ in rows
    ):
        raise ContentError(
            Code.UNSUPPORTED, "this Store does not support checkout updates"
        )
    for _, _, _, sql in _MEMBERS:
        db.execute(sql)
    for kind, name, _, sql in replacement:
        if name in _CHANGES:
            db.execute(f"DROP {kind} {name}")
            db.execute(sql)
    if base_schema(tuple(schema_rows(db))) != rows:
        raise StoreError("InvalidStore", "checkout update schema extension differs")
