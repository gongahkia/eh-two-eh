"""Read-only exact comparison for an explicit historical Save."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from . import content
from .errors import Code, ContentError, require
from .identities import CaptureId, RepositoryId, SnapshotId, StoredObjectId, WorkspaceId
from .object_files import StorageCode, StoreError, io_error
from .observation import (
    _IGNORE,
    _RESERVED,
    _STORE_MARKERS,
    DEFAULT_LIMITS,
    ObservationCode,
    ObservationEvidence,
    ObservationLimits,
    ObservationRefused,
    RawPath,
    _inert_ignore,
    observe_directory,
)
from .private_store import PrivateStore, WorkspaceState

Tree = Mapping[RawPath, content.Entry]
_MAX_SYMLINK = 4095
_MAX_IGNORE = 65536


class PreviewMode(StrEnum):
    IN_PLACE = "in-place"
    COPY_OUT = "copy-out"


class PreviewPolicy(StrEnum):
    M2_1 = "m2.1"


class Change(StrEnum):
    UNCHANGED = "unchanged"
    CREATE = "create"
    REPLACE_CONTENT = "replace-content"
    CHANGE_EXECUTABLE_MODE = "change-executable-mode"
    REPLACE_SYMLINK_TARGET = "replace-symlink-target"
    ADD_DIRECTORY = "add-directory"
    REMOVE_FILE = "remove-file"
    REMOVE_SUBTREE = "remove-subtree"
    FILE_TO_DIRECTORY = "file-to-directory"
    DIRECTORY_TO_FILE = "directory-to-file"
    SYMLINK_TYPE_CONVERSION = "symlink-type-conversion"
    OBSTRUCTION = "obstruction"


class Displaced(StrEnum):
    RECORDED = "recorded"
    UNCAPTURED = "uncaptured"
    UNTRACKED = "untracked"


class Obstruction(StrEnum):
    UNTRACKED = "untracked"
    RESERVED_PATH = "reserved-path"
    UNSUPPORTED_NAME = "unsupported-name"
    UNSUPPORTED_SYMLINK = "unsupported-symlink"
    UNSUPPORTED_IGNORE = "unsupported-ignore"


@dataclass(frozen=True)
class PathChange:
    path: RawPath
    before: content.Entry | None
    after: content.Entry | None
    changes: tuple[Change, ...]
    covered_by: RawPath | None
    displaced: Displaced | None
    obstructions: tuple[Obstruction, ...]


@dataclass(frozen=True)
class RestorePreview:
    repository: RepositoryId
    expected: WorkspaceState
    target: CaptureId
    target_state: SnapshotId
    baseline_state: SnapshotId | None
    current_state: SnapshotId
    observation: ObservationEvidence
    policy: PreviewPolicy
    changes: tuple[PathChange, ...]

    @property
    def status(self) -> Literal["complete", "blocked"]:
        return (
            "blocked" if any(row.obstructions for row in self.changes) else "complete"
        )


@dataclass(frozen=True)
class PreviewRefused:
    code: (
        Code
        | StorageCode
        | ObservationCode
        | Literal["TargetMismatch", "UnsupportedMode"]
    )
    detail: str
    observation: ObservationRefused | None = None

    @property
    def status(self) -> Literal["refused"]:
        return "refused"


def _same_entry(a: content.Entry, b: content.Entry) -> bool:
    return (a.kind, a.mode, a.content) == (b.kind, b.mode, b.content)


def _changes(
    before: content.Entry | None, after: content.Entry | None
) -> tuple[Change, ...]:
    if before is None:
        assert after is not None
        return (Change.ADD_DIRECTORY if after.kind == "directory" else Change.CREATE,)
    if after is None:
        return (
            Change.REMOVE_SUBTREE if before.kind == "directory" else Change.REMOVE_FILE,
        )
    if _same_entry(before, after):
        return (Change.UNCHANGED,)
    if before.mode is content.Mode.SYMLINK or after.mode is content.Mode.SYMLINK:
        return (
            Change.REPLACE_SYMLINK_TARGET
            if before.mode is after.mode
            else Change.SYMLINK_TYPE_CONVERSION,
        )
    if before.kind != after.kind:
        return (
            Change.DIRECTORY_TO_FILE
            if before.kind == "directory"
            else Change.FILE_TO_DIRECTORY,
        )
    result = []
    if before.content != after.content:
        result.append(Change.REPLACE_CONTENT)
    if before.mode != after.mode:
        result.append(Change.CHANGE_EXECUTABLE_MODE)
    return tuple(result)


def _compare(
    desired: Tree,
    current: Tree,
    baseline: Tree,
    defects: Mapping[RawPath, tuple[Obstruction, ...]],
) -> tuple[PathChange, ...]:
    rows = []
    ancestors: list[RawPath] = []
    for path in sorted(current.keys() | desired.keys()):
        while ancestors and path[: len(ancestors[-1])] != ancestors[-1]:
            ancestors.pop()
        before, after = current.get(path), desired.get(path)
        changes = (
            (Change.OBSTRUCTION,) if path[0] == b".git" else _changes(before, after)
        )
        prior = baseline.get(path)
        displaced = None
        obstructions = defects.get(path, ())
        if before is not None and changes != (Change.UNCHANGED,):
            if prior is None:
                displaced = Displaced.UNTRACKED
                obstructions += (Obstruction.UNTRACKED,)
            elif _same_entry(prior, before):
                displaced = Displaced.RECORDED
            else:
                displaced = Displaced.UNCAPTURED
        rows.append(
            PathChange(
                path,
                before,
                after,
                changes,
                ancestors[-1] if ancestors else None,
                displaced,
                obstructions,
            )
        )
        if changes != (Change.UNCHANGED,) and (
            (before is not None and before.kind == "directory")
            or (after is not None and after.kind == "directory")
        ):
            ancestors.append(path)
    return tuple(rows)


def _validate_target(
    tree: Tree,
    verifier: content.Verifier,
    *,
    copy_ignore_bytes: bool = False,
) -> dict[RawPath, tuple[Obstruction, ...]]:
    defects = {}
    for path, entry in tree.items():
        name = path[-1]
        blocked = []
        if (
            name in _RESERVED
            or path[0] == b".git"
            or (
                name in _STORE_MARKERS
                and all(path[:-1] + (p,) in tree for p in _STORE_MARKERS)
            )
        ):
            blocked.append(Obstruction.RESERVED_PATH)
        if len(name) > 255:
            blocked.append(Obstruction.UNSUPPORTED_NAME)
        if entry.mode is content.Mode.SYMLINK:
            assert entry.content is not None
            target = verifier.content(entry.content, max_bytes=_MAX_SYMLINK).data
            if not target or b"\0" in target:
                blocked.append(Obstruction.UNSUPPORTED_SYMLINK)
        if name == _IGNORE and not copy_ignore_bytes:
            if entry.mode in (content.Mode.REGULAR, content.Mode.EXECUTABLE):
                assert entry.content is not None
                rules = verifier.content(entry.content, max_bytes=_MAX_IGNORE).data
                if rules is None or not _inert_ignore(rules):
                    blocked.append(Obstruction.UNSUPPORTED_IGNORE)
            else:
                blocked.append(Obstruction.UNSUPPORTED_IGNORE)
        if blocked:
            defects[path] = tuple(blocked)
    return defects


def _limits(limits: ObservationLimits) -> content.Limits:
    return content.Limits(
        limits.objects, limits.depth, limits.entries, limits.path_bytes
    )


def _retained_tree(
    store: PrivateStore,
    identity: SnapshotId,
    limits: ObservationLimits,
    *,
    target: bool,
) -> tuple[Tree, dict[RawPath, tuple[Obstruction, ...]]]:
    remaining = limits.object_bytes

    def get(oid: StoredObjectId) -> bytes | None:
        nonlocal remaining
        raw = store.files.read(oid, max_bytes=remaining)
        if raw is not None:
            remaining -= len(raw)
        return raw

    verifier = content.Verifier(get, limits=_limits(limits))
    tree = verifier.snapshot(identity, max_file_bytes=0)
    require(
        all(len(path) <= limits.depth for path in tree),
        Code.RESOURCE_LIMIT,
        "retained path depth",
    )
    return tree, _validate_target(tree, verifier) if target else {}


def preview_restore(
    store: PrivateStore,
    repository: RepositoryId,
    workspace: WorkspaceId,
    root: bytes,
    *,
    target: CaptureId,
    target_state: SnapshotId,
    expected: WorkspaceState,
    mode: PreviewMode,
    policy: PreviewPolicy = PreviewPolicy.M2_1,
    limits: ObservationLimits = DEFAULT_LIMITS,
) -> RestorePreview | PreviewRefused:
    """Describe changes from an exact verified observation to an exact retained Save."""
    if (
        type(repository) is not RepositoryId
        or type(workspace) is not WorkspaceId
        or type(target) is not CaptureId
        or type(target_state) is not SnapshotId
        or type(expected) is not WorkspaceState
        or type(mode) is not PreviewMode
        or type(policy) is not PreviewPolicy
    ):
        raise TypeError("exact typed repository, Space, Save, State and mode required")
    if store.repository != repository:
        return PreviewRefused("IdentityMismatch", "unexpected repository")
    if expected.workspace != workspace or target.workspace != workspace:
        return PreviewRefused(
            "TargetMismatch", "expectation and target must belong to the Space"
        )
    if mode is not PreviewMode.IN_PLACE:
        return PreviewRefused(
            "UnsupportedMode", "only in-place restore preview is supported"
        )

    try:
        with store._preview_history(expected, target) as (actual, baseline_state):
            if actual != target_state:
                return PreviewRefused(
                    "TargetMismatch", "target Save references another State"
                )
            desired, defects = _retained_tree(store, target_state, limits, target=True)
            if baseline_state is None:
                baseline: Tree = {}
            elif baseline_state == target_state:
                baseline = desired
            else:
                baseline, _ = _retained_tree(
                    store, baseline_state, limits, target=False
                )

        protected = frozenset(
            (info.st_dev, info.st_ino)
            for fd in (store.files.root, store.files.objects, store.files.locks)
            for info in (os.fstat(fd),)
        )
        with observe_directory(root, limits=limits, _protected=protected) as observed:
            if isinstance(observed, ObservationRefused):
                return PreviewRefused(observed.code, observed.detail, observed)
            current = content.Verifier(
                observed.resolve, limits=_limits(limits)
            ).snapshot(observed.snapshot, max_file_bytes=0)
            changes = _compare(desired, current, baseline, defects)
            with store._preview_history(expected):
                pass
            return RestorePreview(
                repository,
                expected,
                target,
                target_state,
                baseline_state,
                observed.snapshot,
                observed.evidence,
                policy,
                changes,
            )
    except (ContentError, StoreError, OSError) as error:
        refusal = io_error(error) if isinstance(error, OSError) else error
        return PreviewRefused(refusal.code, str(refusal))
