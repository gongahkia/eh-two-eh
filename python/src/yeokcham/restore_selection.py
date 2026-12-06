"""Compose selected historical file entries onto a sampled working State."""

import hashlib
from itertools import pairwise

from . import codec, content
from .composition import valid_path
from .errors import Code, require
from .identities import SnapshotId, StoredObjectId
from .observation import (
    _IGNORE,
    _RESERVED,
    DEFAULT_LIMITS,
    RawPath,
    Resolver,
)
from .public_projection import _assemble

_MAX_BYTES = 65536
_MAX_PATHS = 128


def _valid(path: RawPath) -> bool:
    return (
        valid_path(path)
        and len(path) <= DEFAULT_LIMITS.depth
        and all(len(component) <= 255 for component in path)
        and len(b"/".join(path)) <= 4095
        and path[0] != b".git"
        and not (_RESERVED | {_IGNORE}).intersection(path)
    )


def selection_wire(paths: tuple[RawPath, ...]) -> bytes:
    require(
        type(paths) is tuple
        and 0 < len(paths) <= _MAX_PATHS
        and all(_valid(path) for path in paths),
        Code.INVALID_CONTENT,
        "select 1 to 128 relative file paths outside reserved and ignore metadata",
    )
    ordered = tuple(sorted(paths))
    require(
        all(left != right[: len(left)] for left, right in pairwise(ordered)),
        Code.INVALID_CONTENT,
        "restore paths overlap or repeat",
    )
    raw = codec.encode([b"/".join(path) for path in ordered])
    require(len(raw) <= _MAX_BYTES, Code.RESOURCE_LIMIT, "restore selection byte limit")
    return raw


def decode_selection(raw: bytes) -> tuple[RawPath, ...]:
    value = codec.decode(
        raw, max_bytes=_MAX_BYTES, max_items=_MAX_PATHS + 1, max_depth=2
    )
    require(isinstance(value, list), Code.INVALID_ENCODING, "restore selection shape")
    assert isinstance(value, list)
    selected = []
    for path in value:
        require(
            isinstance(path, bytes), Code.INVALID_ENCODING, "restore selection path"
        )
        assert isinstance(path, bytes)
        selected.append(tuple(path.split(b"/")))
    paths = tuple(selected)
    require(selection_wire(paths) == raw, Code.NONCANONICAL, "restore selection order")
    return paths


def selection_identity(key: bytes, raw: bytes) -> bytes:
    # Separate fresh previews even when edits have not advanced the current Save.
    return hashlib.sha256(
        b"yeokcham/restore-selection/v1\0" + bytes([len(key)]) + key + raw
    ).digest()


def compose_restore(
    working: SnapshotId,
    historical: SnapshotId,
    resolve: Resolver,
    paths: tuple[RawPath, ...],
) -> tuple[SnapshotId, dict[StoredObjectId, bytes]]:
    verifier = content.Verifier(resolve)
    current = verifier.snapshot_structure(working)
    saved = verifier.snapshot_structure(historical)
    for path in paths:
        entry = saved.get(path)
        before = current.get(path)
        require(
            entry is not None and entry.kind == "file",
            Code.INVALID_CONTENT,
            f"selected path must be a file or symlink in the historical Save: {b'/'.join(path)!r}",
        )
        require(
            before is None or before.kind == "file",
            Code.INVALID_CONTENT,
            f"working directory obstructs selected path: {b'/'.join(path)!r}",
        )
        for depth in range(1, len(path)):
            parent = path[:depth]
            folder = current.get(parent)
            require(
                folder is not None and folder.kind == "directory",
                Code.INVALID_CONTENT,
                f"selected path needs an existing working directory: {b'/'.join(parent)!r}",
            )
        assert entry is not None
        current[path] = entry
    return _assemble(current)
