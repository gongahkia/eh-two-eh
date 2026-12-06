"""Find retained private Saves using paths and local labels."""

import os
import re
from functools import cache
from heapq import nsmallest
from pathlib import Path

from .cli_context import (
    _DIRECTORY,
    _private_directory,
    _publish_locator,
    _read_small,
)
from .content import Verifier
from .copy_out_recovery_store import CopyOutRecoveryReader
from .errors import Code, ContentError, require
from .identities import CaptureId, SnapshotId, WorkspaceId
from .object_files import StoreError, checked_path, private_stat
from .observation import _fd
from .private_store import MAX_SEQUENCE
from .save_reference import SaveReference, verify_reference

_SEARCH_WINDOW = 256
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


def path_history(
    reader: CopyOutRecoveryReader,
    space: WorkspaceId,
    path: tuple[bytes, ...],
    before: int | None,
    limit: int,
) -> dict[str, object]:
    if not 1 <= limit <= 1000 or (
        before is not None and not 0 < before <= MAX_SEQUENCE
    ):
        raise ValueError(
            "path history requires a limit of 1..1000 and a positive --before"
        )
    store = reader._metadata
    matches = []
    scanned = 0
    with store._reader():
        with store._connection() as db:
            store._state(db, space)
            rows = db.execute(
                """SELECT s.seq,s.snapshot,s.parent,p.snapshot FROM save s
                   LEFT JOIN save p ON p.space=s.space AND p.seq=s.parent
                   WHERE s.space=? AND s.seq<? ORDER BY s.seq DESC LIMIT ?""",
                (
                    space.raw,
                    MAX_SEQUENCE if before is None else before,
                    _SEARCH_WINDOW + 1,
                ),
            ).fetchall()
        verifier = Verifier(store._files.read_frame)

        @cache
        def fingerprint(raw: bytes | None) -> tuple[int | None, bytes] | None:
            return (
                None if raw is None else verifier.snapshot_path(SnapshotId(raw), path)
            )

        for sequence, raw, parent, parent_raw in rows[:_SEARCH_WINDOW]:
            scanned += 1
            current, previous = fingerprint(raw), fingerprint(parent_raw)
            if current == previous:
                continue
            change = (
                "added"
                if previous is None
                else "removed"
                if current is None
                else "changed"
            )
            match = {
                "save": sequence,
                "parent": parent,
                "change": change,
                "reference": str(
                    SaveReference(
                        store.repository, CaptureId(space, sequence), SnapshotId(raw)
                    )
                ),
            }
            if change == "removed":
                match["previous_reference"] = str(
                    SaveReference(
                        store.repository,
                        CaptureId(space, parent),
                        SnapshotId(parent_raw),
                    )
                )
            matches.append(match)
            if len(matches) == limit:
                break
    return {
        "space": space.hex(),
        "path": os.fsdecode(b"/".join(path)),
        "saves": matches,
        "searched": scanned,
        "next_before": rows[scanned - 1][0] if scanned < len(rows) else None,
    }


def label_name(name: str) -> str:
    if _LABEL.fullmatch(name) is None:
        raise ValueError(
            "use a label of 1–64 letters, digits, dots, underscores or hyphens beginning with a letter or digit"
        )
    return name


def _label(reader: CopyOutRecoveryReader, folder: int, name: str) -> SaveReference:
    try:
        raw = _read_small(folder, os.fsencode(name), private=True)
    except FileNotFoundError as error:
        raise ContentError(
            Code.UNAVAILABLE, f"no private label named {name}"
        ) from error
    try:
        saved = SaveReference.parse(raw.decode("ascii").removesuffix("\n"))
    except ValueError as error:
        raise StoreError("InvalidStore", "invalid private Save label") from error
    require(
        raw == f"{saved}\n".encode("ascii")
        and saved.repository == reader._metadata.repository,
        Code.INTEGRITY,
        "private label differs from its repository or canonical reference",
    )
    return saved


def labels(
    reader: CopyOutRecoveryReader,
    store: Path,
    *,
    after: str | None,
    limit: int,
) -> dict[str, object]:
    if not 1 <= limit <= 100:
        raise ValueError("label page requires a limit of 1..100")
    path = checked_path(store.parent / "labels")
    try:
        fd = os.open(path, _DIRECTORY)
    except FileNotFoundError:
        return {"labels": [], "next_after": None}
    with _fd(fd) as folder:
        private_stat(folder, directory=True)
        with os.scandir(folder) as entries:
            names = nsmallest(
                limit + 1,
                (
                    entry.name
                    for entry in entries
                    if _LABEL.fullmatch(entry.name)
                    and (after is None or entry.name > after)
                ),
            )
        page = names[:limit]
        return {
            "labels": [
                {"name": name, "reference": str(_label(reader, folder, name))}
                for name in page
            ],
            "next_after": page[-1] if len(names) > limit else None,
        }


def save_label(
    reader: CopyOutRecoveryReader, store: Path, name: str, source: SaveReference | None
) -> dict[str, object]:
    label_name(name)
    path = checked_path(store.parent / "labels")
    if source is not None:
        verify_reference(reader, source)
        _private_directory(path)
    try:
        fd = os.open(path, _DIRECTORY)
    except FileNotFoundError as error:
        raise ContentError(
            Code.UNAVAILABLE, f"no private label named {name}"
        ) from error
    with _fd(fd) as folder:
        private_stat(folder, directory=True)
        if source is not None:
            _publish_locator(folder, os.fsencode(name), f"{source}\n".encode("ascii"))
        saved = _label(reader, folder, name)
        if source is not None:
            if saved != source:
                raise StoreError(
                    "RequestMismatch", "this private label already names another Save"
                )
            os.fsync(folder)
        else:
            verify_reference(reader, saved)
    return {"name": name, "reference": str(saved)}
