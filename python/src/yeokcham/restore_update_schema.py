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

_CARRY: Schema = (
    (
        "table",
        "restore_update_carry",
        "restore_update_carry",
        """CREATE TABLE restore_update_carry(
    intent BLOB PRIMARY KEY REFERENCES restore_update_intent(intent),
    choices BLOB NOT NULL CHECK(length(choices) BETWEEN 1 AND 65536)
) STRICT""",
    ),
    (
        "trigger",
        "restore_update_carry_scope",
        "restore_update_carry",
        """CREATE TRIGGER restore_update_carry_scope BEFORE INSERT ON restore_update_carry
WHEN NOT EXISTS(SELECT 1 FROM restore_plan_intent i WHERE i.id=NEW.intent AND substr(i.wire,1,3)=x'910d05')
BEGIN SELECT RAISE(ABORT,'carry requires a version-five checkout update'); END""",
    ),
    *(
        (
            "trigger",
            f"restore_update_carry_no_{verb.lower()}",
            "restore_update_carry",
            (
                f"CREATE TRIGGER restore_update_carry_no_{verb.lower()} BEFORE {verb} ON restore_update_carry\n"
                "BEGIN SELECT RAISE(ABORT,'immutable checkout update choices'); END"
            ),
        )
        for verb in ("UPDATE", "DELETE")
    ),
)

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

_CARRY_CHANGES = {
    "restore_update_intent_scope": (
        "substr(i.wire,1,3)=x'900d04'",
        "substr(i.wire,1,3) IN (x'900d04',x'910d05')",
    ),
    "restore_retention_scope": (
        "AND u.snapshot=NEW.target AND NEW.working=NEW.baseline",
        """AND ((u.snapshot=NEW.target AND NEW.working=NEW.baseline)
                         OR EXISTS(SELECT 1 FROM restore_update_carry x WHERE x.intent=u.intent))""",
    ),
    "restore_update_result_scope": (
        "AND w.next_seq=i.expected_next AND w.next_seq=NEW.save",
        """AND w.next_seq=NEW.save
      AND EXISTS(SELECT 1 FROM restore_prepared p WHERE p.operation=o.id
                 AND w.next_seq=i.expected_next+(p.reserved_seq IS NOT NULL))""",
    ),
    "request_complete": (
        "AND u.snapshot=OLD.snapshot",
        """AND EXISTS(SELECT 1 FROM restore_staged s JOIN restore_retention h
                          ON h.operation=s.operation AND h.key=s.capture_key
                         WHERE s.operation=o.id AND h.target=OLD.snapshot)""",
    ),
}


def _updated(
    rows: Schema, changes: dict[str, tuple[str, str]], *, reverse: bool = False
) -> Schema | None:
    result = []
    changed = set()
    for kind, name, table, sql in rows:
        change = changes.get(name)
        if change is not None:
            previous, replacement = change[::-1] if reverse else change
            if sql.count(previous) != 1:
                return None
            sql = sql.replace(previous, replacement)
            changed.add(name)
        result.append((kind, name, table, sql))
    return tuple(result) if changed == changes.keys() else None


def _without_extension(
    rows: Schema, members: Schema, changes: dict[str, tuple[str, str]]
) -> Schema:
    if not all(item in rows for item in members):
        return rows
    members_removed = tuple(item for item in rows if item not in members)
    previous = _updated(members_removed, changes, reverse=True)
    return (
        previous
        if previous is not None and _updated(previous, changes) == members_removed
        else rows
    )


@lru_cache(maxsize=16)
def base_schema(rows: Schema) -> Schema:
    return _without_extension(
        _without_extension(rows, _CARRY, _CARRY_CHANGES), _MEMBERS, _CHANGES
    )


def installed(db: sqlite3.Connection) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='restore_update_intent'"
        ).fetchone()
        is not None
    )


def install(db: sqlite3.Connection, *, carry: bool = False) -> None:
    from . import restore_selection_schema

    if not installed(db):
        restore_selection_schema.install(db)
        _install(db, _MEMBERS, _CHANGES)
    if (
        carry
        and db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='restore_update_carry'"
        ).fetchone()
        is None
    ):
        _install(db, _CARRY, _CARRY_CHANGES)


def _install(
    db: sqlite3.Connection, members: Schema, changes: dict[str, tuple[str, str]]
) -> None:
    rows = tuple(schema_rows(db))
    replacement = _updated(rows, changes)
    if replacement is None or not any(
        name == "workflow_checkout" for _, name, _, _ in rows
    ):
        raise ContentError(
            Code.UNSUPPORTED, "this Store does not support checkout updates"
        )
    for _, _, _, sql in members:
        db.execute(sql)
    for kind, name, _, sql in replacement:
        if name in changes:
            db.execute(f"DROP {kind} {name}")
            db.execute(sql)
    if _without_extension(tuple(schema_rows(db)), members, changes) != rows:
        raise StoreError("InvalidStore", "checkout update schema extension differs")
