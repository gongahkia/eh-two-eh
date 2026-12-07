"""Read an authenticated archive's completed SQLite image defensively."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager

from . import (
    archive_workflow_schema,
    governed_workflow_schema,
    membership_receipt_schema,
    restore_selection_schema,
    review_composed_schema,
    review_workflow_schema,
)
from .errors import Code, require
from .identities import RepositoryId
from .object_files import StoreError
from .private_schema import APPLICATION_ID, schema_rows

_PROFILES = {
    module.PROFILE: module.expected_schema
    for module in (
        archive_workflow_schema,
        governed_workflow_schema,
        review_workflow_schema,
        review_composed_schema,
    )
}


@contextmanager
def archive_image(
    raw: bytes, repo: RepositoryId
) -> Iterator[tuple[sqlite3.Connection, str]]:
    try:
        with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
            db.deserialize(raw)
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            require(
                db.execute("PRAGMA application_id").fetchone() == (APPLICATION_ID,)
                and db.execute("PRAGMA user_version").fetchone() == (2,),
                Code.UNSUPPORTED,
                "archive is not a qualified SQLite image",
            )
            found = db.execute("SELECT singleton,id,profile FROM repository").fetchall()
            rows = archive_workflow_schema.base_schema(
                restore_selection_schema.base_schema(tuple(schema_rows(db)))
            )
            if len(found) == 1 and found[0][2] == governed_workflow_schema.PROFILE:
                rows = membership_receipt_schema.base_schema(rows)
            require(
                len(found) == 1
                and found[0][:2] == (1, repo.raw)
                and found[0][2] in _PROFILES
                and (
                    rows == _PROFILES[found[0][2]]()
                    or (
                        found[0][2] == governed_workflow_schema.PROFILE
                        and rows == governed_workflow_schema.portable_schema()
                    )
                ),
                Code.UNSUPPORTED,
                "archive SQLite profile or repository differs",
            )
            require(
                db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                and db.execute("PRAGMA foreign_key_check").fetchone() is None,
                Code.INTEGRITY,
                "archive SQLite image is inconsistent",
            )
            yield db, found[0][2]
    except sqlite3.Error as error:
        raise StoreError("InvalidStore", "invalid archived SQLite image") from error
