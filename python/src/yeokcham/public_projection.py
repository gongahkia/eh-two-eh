"""Derive an exact public projection from approved private selections."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import pairwise

from . import codec, content
from .composition import Path, valid_path
from .errors import Code, require
from .identities import SnapshotId, StoredObjectId, TreeId

Resolver = Callable[[StoredObjectId], bytes | None]
_DEFAULT_LIMITS = content.Limits()


@dataclass(frozen=True)
class Selection:
    path: Path
    delete: bool = False


@dataclass(frozen=True)
class PublicProjection:
    basis: SnapshotId
    result: SnapshotId
    scope: tuple[Path, ...]
    new_trees: tuple[tuple[StoredObjectId, bytes], ...]
    selected_objects: tuple[StoredObjectId, ...]


def _covered(path: Path, roots: set[Path]) -> bool:
    return any(path[:size] in roots for size in range(1, len(path) + 1))


def changed_scope(
    baseline: dict[Path, content.Entry], result: dict[Path, content.Entry]
) -> tuple[Path, ...]:
    changes = {
        path
        for path in baseline.keys() | result.keys()
        if baseline.get(path) != result.get(path)
    }
    return tuple(sorted(path for path in changes if not _covered(path[:-1], changes)))


def _assemble(
    entries: dict[Path, content.Entry],
) -> tuple[SnapshotId, dict[StoredObjectId, bytes]]:
    directories: dict[Path, list[content.File | content.Directory]] = {(): []}
    objects: dict[StoredObjectId, bytes] = {}

    def put(raw: bytes) -> StoredObjectId:
        identity = codec.object_id(raw)
        objects[identity] = raw
        return identity

    for path, entry in entries.items():
        children = directories.setdefault(path[:-1], [])
        if entry.kind == "directory":
            directories.setdefault(path, [])
        else:
            assert entry.mode is not None and entry.content is not None
            children.append(content.File(path[-1], entry.mode, entry.content))
    for path in sorted((path for path in directories if path), key=len, reverse=True):
        tree = TreeId(put(content.encode_tree(directories[path])).raw)
        directories[path[:-1]].append(content.Directory(path[-1], tree))
    root = TreeId(put(content.encode_tree(directories[()])).raw)
    return SnapshotId(put(content.encode_snapshot(root)).raw), objects


def project_public(
    *,
    basis: SnapshotId,
    public: Resolver,
    source: SnapshotId,
    private: Resolver,
    selections: tuple[Selection, ...],
    limits: content.Limits = _DEFAULT_LIMITS,
) -> PublicProjection:
    """Overlay exact selected values or explicit deletions on a verified public State."""
    require(
        type(selections) is tuple
        and 0 < len(selections) <= 16384
        and all(
            type(item) is Selection
            and type(item.delete) is bool
            and valid_path(item.path)
            for item in selections
        ),
        Code.INVALID_CONTENT,
        "exact typed public selections required",
    )
    chosen = tuple(sorted(selections, key=lambda item: item.path))
    require(
        all(
            left.path != right.path[: len(left.path)]
            for left, right in pairwise(chosen)
        ),
        Code.INVALID_CONTENT,
        "overlapping public selections",
    )
    requested = {item.path for item in chosen}
    baseline = {
        path: replace(entry, data=None)
        for path, entry in content.Verifier(public, limits=limits)
        .snapshot(basis, max_file_bytes=0)
        .items()
    }
    captured = content.Verifier(private, limits=limits).snapshot_structure(source)
    for item in chosen:
        if item.delete:
            require(
                item.path not in captured and item.path in baseline,
                Code.INVALID_CONTENT,
                "explicit deletion requires captured absence and a public preimage",
            )
        else:
            require(
                item.path in captured, Code.UNAVAILABLE, "selected source path absent"
            )

    next_entries = {
        path: value for path, value in baseline.items() if not _covered(path, requested)
    }
    selected = {
        path: value for path, value in captured.items() if _covered(path, requested)
    }
    next_entries.update(selected)
    for path in selected:
        for size in range(1, len(path)):
            parent = next_entries.setdefault(path[:size], content.Entry("directory"))
            require(
                parent.kind == "directory",
                Code.INVALID_CONTENT,
                "unselected public file obstructs selected path",
            )

    scope = changed_scope(baseline, next_entries)
    require(bool(scope), Code.INVALID_CONTENT, "selection has no public effect")
    result, trees = _assemble(next_entries)

    authentic: set[StoredObjectId] = set()
    seen: set[StoredObjectId] = set()

    def admit(identity: StoredObjectId) -> bytes | None:
        authentic.add(identity)
        return private(identity)

    verifier = content.Verifier(admit, limits=limits)
    for entry in selected.values():
        if entry.content is not None and StoredObjectId(entry.content.raw) not in seen:
            verifier._content(entry.content, 0, False, seen)

    def resolve(identity: StoredObjectId) -> bytes | None:
        if identity in trees:
            return trees[identity]
        if identity in authentic:
            return private(identity)
        return public(identity)

    content.Verifier(resolve, limits=limits).snapshot(result, max_file_bytes=0)
    return PublicProjection(
        basis,
        result,
        scope,
        tuple(sorted(trees.items(), key=lambda item: item[0].raw)),
        tuple(sorted(authentic, key=lambda identity: identity.raw)),
    )
