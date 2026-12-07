"""Project authenticated private history without activating old native state."""

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from . import archive_limits
from .archive_coverage import (
    ArchiveHistory,
    CiphertextId,
    SegmentedObjects,
    verify_archived_saves,
)
from .detached_store import DetachedStore, SpaceState
from .errors import Code, require
from .identities import CaptureId, SnapshotId, StoredObjectId, WorkspaceId
from .private_store import _key

_MAX_DRAFTS = 16384
_PORTABLE_ORIGIN = "SELECT 1 FROM sqlite_schema WHERE name='archive_install'"


@dataclass(frozen=True)
class PortableHistory:
    manifest: CiphertextId
    spaces: tuple[tuple[bytes, int, int | None, int | None], ...]
    requests: tuple[tuple[object, ...], ...]
    saves: tuple[tuple[bytes, int, int | None, bytes, bytes | None, bytes | None], ...]
    drafts: tuple[
        tuple[bytes, bytes, bytes, int, int, int | None, bytes, int, bytes, bytes], ...
    ]
    closed: tuple[tuple[bytes], ...]

    def cursors(self) -> tuple[SpaceState, ...]:
        return tuple(
            SpaceState(
                space, version, None if seq is None else CaptureId(space, seq), next_seq
            )
            for raw, version, seq, next_seq in self.spaces
            for space in (WorkspaceId(raw),)
        )

    def roots(self) -> set[SnapshotId]:
        return {SnapshotId(row[3]) for row in self.saves} | {
            SnapshotId(raw) for row in self.requests if isinstance(raw := row[5], bytes)
        }


def project_history(
    db: sqlite3.Connection,
    expected: ArchiveHistory,
    manifest: CiphertextId,
    inventory: set[StoredObjectId],
) -> PortableHistory:
    verify_archived_saves(db, expected)
    spaces = tuple(
        db.execute("SELECT id,version,cursor,next_seq FROM space ORDER BY id")
    )
    require(len(spaces) <= 4096, Code.RESOURCE_LIMIT, "archive Space count")
    requests = tuple(
        db.execute(
            """SELECT space,key,digest,expected_version,parent,snapshot,state,
                      changed,result_seq,result_version
               FROM save_request ORDER BY space,key LIMIT ?""",
            (archive_limits.SAVE_REQUESTS + 1,),
        )
    )
    require(
        len(requests) <= archive_limits.SAVE_REQUESTS,
        Code.RESOURCE_LIMIT,
        "archive Save request count",
    )
    versions = {space: version for space, version, _, _ in spaces}
    ordinary: set[CaptureId] = set()
    roots = []
    for space, key, _, version, _, raw, _, _, _, _ in requests:
        _key(key)
        workspace = WorkspaceId(space)
        found = DetachedStore._request(db, workspace, key)
        require(
            found is not None
            and version <= versions[space]
            and StoredObjectId(raw) in inventory
            and (found.result is None or found.result.version <= versions[space]),
            Code.INTEGRITY,
            "archive Save request exceeds its verified history or object inventory",
        )
        if found is not None and found.result is not None and found.result.changed:
            ordinary.add(found.result.capture)
        roots.append((space, key, raw))
    require(
        tuple(
            db.execute(
                "SELECT space,key,snapshot FROM root ORDER BY space,key LIMIT ?",
                (len(roots) + 1,),
            )
        )
        == tuple(roots),
        Code.INTEGRITY,
        "archive Save request roots differ",
    )

    portable = db.execute(_PORTABLE_ORIGIN).fetchone() is not None
    columns = "archive_origin" if portable else "NULL"
    saves = []
    latest = {}
    for space, seq, parent, raw, key, operation, origin in db.execute(
        f"""SELECT space,seq,parent,snapshot,key,
                   coalesce(restore_operation,keep_operation,safety_operation),{columns}
            FROM save ORDER BY space,seq"""
    ):
        capture = CaptureId(WorkspaceId(space), seq)
        require(
            StoredObjectId(raw) in inventory and (key is None or capture in ordinary),
            Code.INTEGRITY,
            "archived Save differs from its verified request or object inventory",
        )
        if operation is not None:
            origin = manifest.raw + operation
        saves.append((space, seq, parent, raw, key, origin))
        latest[space] = seq
    for space, _, cursor, next_seq in spaces:
        end = latest.get(space, -1)
        require(
            (end >= 0) == (cursor is not None) and (next_seq is None or end < next_seq),
            Code.INTEGRITY,
            "archive Space cursor or allocator differs from its retained Saves",
        )

    drafts = tuple(
        db.execute(
            "SELECT * FROM restore_draft ORDER BY space,key LIMIT ?",
            (_MAX_DRAFTS + 1,),
        )
    )
    require(len(drafts) <= _MAX_DRAFTS, Code.RESOURCE_LIMIT, "archive draft count")
    return PortableHistory(
        manifest,
        spaces,
        requests,
        tuple(saves),
        drafts,
        tuple(db.execute("SELECT draft FROM draft_close ORDER BY draft")),
    )


def install_portable_history(
    store: DetachedStore,
    history: PortableHistory,
    objects: Mapping[StoredObjectId, bytes],
    progress: Callable[[str], None] | None = None,
) -> None:
    with store._connection() as db:
        existing = db.execute("SELECT manifest FROM archive_install").fetchone()
        if existing is not None:
            require(
                existing == (history.manifest.raw,),
                Code.INTEGRITY,
                "archive stage pins differ",
            )
            return
    if isinstance(objects, SegmentedObjects):
        # The authenticated catalog has already proved the entire closure. Stage
        # each immutable frame once before publishing the verified projection.
        total = len(objects)
        reused = 0
        for index, identity in enumerate(objects, 1):
            if store._files.sync_present_frame(identity):
                reused += 1
            else:
                raw = objects[identity]
                store._files.put(identity, len(raw), iter((raw,)))
            if progress is not None and (
                index % archive_limits.PAGE_ROWS == 0 or index == total
            ):
                progress(f"Staged {index}/{total} archive objects ({reused} reused).")
        store._files.sync_existing_directory()
    else:
        for snapshot in sorted(history.roots(), key=lambda identity: identity.raw):
            store._publish(snapshot, objects.get, reuse_existing=True)
    with store._transaction("archive-install") as db:
        require(
            db.execute("SELECT 1 FROM space LIMIT 1").fetchone() is None,
            Code.INTEGRITY,
            "portable archive needs an empty private stage",
        )
        # Import authentic historical facts in one unpublished transaction. The
        # command triggers describe live Space transitions; foreign keys and
        # constraints stay active while loading the already validated projection.
        db.execute("PRAGMA defer_foreign_keys=ON")
        triggers = sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER
        db.setconfig(triggers, False)
        try:
            db.executemany("INSERT INTO space VALUES(?,?,?,?)", history.spaces)
            db.executemany(
                "INSERT INTO save_request VALUES(?,?,?,?,?,?,?,?,?,?)", history.requests
            )
            db.executemany(
                "INSERT INTO root VALUES(?,?,?)",
                ((row[0], row[1], row[5]) for row in history.requests),
            )
            db.executemany(
                "INSERT INTO save(space,seq,parent,snapshot,key,archive_origin) VALUES(?,?,?,?,?,?)",
                history.saves,
            )
            db.executemany(
                "INSERT INTO restore_draft VALUES(?,?,?,?,?,?,?,?,?,?)", history.drafts
            )
            db.executemany("INSERT INTO draft_close VALUES(?)", history.closed)
            db.execute(
                "INSERT INTO archive_install VALUES(1,?)", (history.manifest.raw,)
            )
            require(
                db.execute("PRAGMA foreign_key_check").fetchone() is None,
                Code.INTEGRITY,
                "portable archive projection has inconsistent references",
            )
        finally:
            db.setconfig(triggers, True)
