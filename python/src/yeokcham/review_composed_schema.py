"""Fresh local schema combining exact composition with required review."""

import sqlite3
from contextlib import closing
from functools import cache

from . import reference_composed_schema, review_workflow_schema
from .private_schema import schema_rows

PROFILE = "attached-reviewed-workflow-v2"
MARKER = b"YEOKCHAM-PY-PRIVATE\n2\nattached-reviewed-workflow-v2\n"

DDL = (
    review_workflow_schema.DDL.replace(
        f"'{review_workflow_schema.PROFILE}'", f"'{PROFILE}'"
    )
    + reference_composed_schema.COMPOSITION
)


def install(connection: sqlite3.Connection, *, ddl: str = DDL) -> None:
    review_workflow_schema.install(connection, ddl=ddl)


@cache
def expected_schema() -> tuple[tuple[str, str, str, str], ...]:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        install(db)
        return tuple(schema_rows(db))
