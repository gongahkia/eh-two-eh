"""Explicit reclamation of unreachable objects in a pending-aware detached store."""

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial

from . import _observation_linux as linux
from . import content, detached_schema
from .attachment_writer import _RENAME_NOREPLACE
from .detached_store import DetachedStore
from .errors import Code, require
from .identities import SnapshotId, StoredObjectId
from .object_files import StoreError, cleanup_preserving_error
from .observation import _fd
from .private_store import _errors

_LIMIT = 262144
_PREFIX = ".quarantine-"


@dataclass(frozen=True)
class ReclamationPlan:
    unreachable: tuple[StoredObjectId, ...]
    quarantined: tuple[StoredObjectId, ...]


@contextmanager
def _reachable(
    store: DetachedStore, *, write: bool = False
) -> Iterator[set[StoredObjectId]]:
    if store.profile != detached_schema.PROFILE or (write and store._read_only):
        raise StoreError(
            "InvalidStore", "reclamation needs the detached pending profile"
        )
    with (
        _errors(),
        store._files.locked("publication", exclusive=True, read_only=not write),
    ):
        with store._connection() as db:
            require(
                db.execute("PRAGMA foreign_key_check").fetchone() is None,
                Code.INTEGRITY,
                "inconsistent detached roots",
            )
            roots = db.execute(
                "SELECT DISTINCT snapshot FROM root LIMIT ?", (_LIMIT + 1,)
            ).fetchall()
        require(len(roots) <= _LIMIT, Code.RESOURCE_LIMIT, "reclamation root limit")
        marked: set[StoredObjectId] = set()
        visits = 0

        def read(identity: StoredObjectId) -> bytes | None:
            nonlocal visits
            marked.add(identity)
            visits += 1
            require(
                len(marked) <= _LIMIT and visits <= 4 * _LIMIT,
                Code.RESOURCE_LIMIT,
                "reclamation closure limit",
            )
            return store._files.read_frame(identity)

        verify = content.Verifier(read)
        for (raw,) in roots:
            verify.snapshot(SnapshotId(raw), max_file_bytes=0)
        yield marked


def plan_reclamation(store: DetachedStore) -> ReclamationPlan:
    """Inspect owned names after proving every retained closure."""
    with (
        _reachable(store) as marked,
        _fd(os.open(".", linux.DIRECTORY, dir_fd=store._files.objects)) as directory,
        os.scandir(directory) as entries,
    ):
        orphaned: list[StoredObjectId] = []
        quarantined: list[StoredObjectId] = []
        for count, entry in enumerate(entries, 1):
            require(count <= _LIMIT, Code.RESOURCE_LIMIT, "reclamation directory limit")
            name = entry.name.removeprefix(_PREFIX)
            if len(name) != 64 or not entry.is_file(follow_symlinks=False):
                continue
            try:
                identity = StoredObjectId.from_hex(name)
            except ValueError:
                continue
            if identity not in marked and identity.hex() == name:
                target = orphaned if entry.name == name else quarantined
                target.append(identity)
        return ReclamationPlan(
            tuple(sorted(orphaned, key=lambda item: item.raw)),
            tuple(sorted(quarantined, key=lambda item: item.raw)),
        )


def reclaim_objects(
    store: DetachedStore, selected: tuple[StoredObjectId, ...], *, purge: bool = False
) -> tuple[StoredObjectId, ...]:
    """Quarantine exact unreferenced names, or purge already quarantined names."""
    if len(selected) > _LIMIT or any(
        type(item) is not StoredObjectId for item in selected
    ):
        raise ValueError("bounded exact reclamation selection required")
    if len(set(selected)) != len(selected):
        raise ValueError("duplicate reclamation selection")

    with _reachable(store, write=True) as marked:
        require(
            marked.isdisjoint(selected),
            Code.INTEGRITY,
            "a selected object is now retained",
        )
        files = store._files
        changed = []
        for identity in selected:
            source = files.object_name(identity, quarantined=purge)
            destination = files.object_name(identity, quarantined=True)
            fd = files._open_canonical(identity, quarantined=purge)
            if fd is None:
                if not purge and files.read_quarantined(identity) is not None:
                    continue
                if purge:
                    continue
                raise StoreError("RecoveryRequired", "selected object is missing")
            with cleanup_preserving_error(partial(os.close, fd)):
                info = os.fstat(fd)
                files._read_verified(fd, identity)
                require(
                    stat.S_IMODE(info.st_mode) == 0o400 and info.st_nlink == 1,
                    Code.INTEGRITY,
                    "selected object has unexpected permissions or aliases",
                )
                files.check_binding()
                current = os.stat(source, dir_fd=files.objects, follow_symlinks=False)
                require(
                    (info.st_dev, info.st_ino) == (current.st_dev, current.st_ino),
                    Code.INTEGRITY,
                    "selected object name changed",
                )
                if purge:
                    os.unlink(source, dir_fd=files.objects)
                else:
                    linux._checked(
                        linux._LIBC.renameat2(
                            files.objects,
                            os.fsencode(source),
                            files.objects,
                            os.fsencode(destination),
                            _RENAME_NOREPLACE,
                        )
                    )
                changed.append(identity)
                files.event(
                    "reclamation-purged" if purge else "reclamation-quarantined"
                )
        os.fsync(files.objects)
        return tuple(changed)
