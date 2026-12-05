"""Compute a three-way carry of selected private file changes."""

from dataclasses import dataclass

from . import content
from .composition import Node, Path, merge_state, valid_path
from .errors import Code, ContentError, require
from .identities import SnapshotId, StoredObjectId
from .normalization_budget import BudgetExceeded, Counter, Limits
from .public_projection import _assemble
from .reference_workflow_store import ReferenceWorkflowReader
from .save_reference import SaveReference, references, verify_reference

_MAX_MERGE_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class Carry:
    base: SaveReference
    state: SnapshotId | None
    frames: dict[StoredObjectId, bytes]
    conflicts: tuple[Path, ...]


def _merge_file(
    verifier: content.Verifier,
    base: content.Entry | None,
    current: content.Entry | None,
    private: content.Entry | None,
    frames: dict[StoredObjectId, bytes],
    counter: Counter,
    path: Path,
) -> tuple[bool, content.Entry | None]:
    if current == private or private == base:
        return True, current
    if current == base:
        return True, private
    nodes = []
    for entry in (base, current, private):
        if entry is None or entry.content is None or entry.mode is None:
            return False, None
        raw = verifier.content(entry.content, max_bytes=_MAX_MERGE_BYTES).data
        if raw is None:
            return False, None
        nodes.append(Node(entry.mode, raw))
    merged, value = merge_state(nodes[0], nodes[1], nodes[2], counter, path)
    if not merged or value is None:
        return False, None
    identity = content.write_content(
        (value.data,), frames.__setitem__, expected_size=len(value.data)
    )
    return True, content.Entry("file", value.mode, content=identity)


def plan_carry(
    reader: ReferenceWorkflowReader,
    source: SaveReference,
    target: SaveReference,
    base: SaveReference | None,
    paths: tuple[Path, ...],
    choices: dict[Path, bool],
) -> Carry:
    require(
        1 <= len(paths) <= 1000 and all(valid_path(path) for path in paths),
        Code.INVALID_CONTENT,
        "select 1–1000 exact file paths",
    )
    unique = set(paths)
    require(
        len(unique) == len(paths)
        and all(
            not any(path[:depth] in unique for depth in range(1, len(path)))
            for path in paths
        )
        and choices.keys() <= unique,
        Code.INVALID_CONTENT,
        "use distinct file paths and choose only among selected paths",
    )
    verify_reference(reader, source)
    verify_reference(reader, target)
    if base is None:
        _, base = references(reader, source.capture)
        if base is None:
            raise ContentError(
                Code.INVALID_CONTENT,
                "this Save has no starting point; supply its original Save with --base",
            )
    verify_reference(reader, base)
    metadata = reader._metadata
    frames: dict[StoredObjectId, bytes] = {}
    conflicts = []
    counter = Counter(Limits())
    with metadata._reader():
        verifier = content.Verifier(metadata._files.read_frame)
        original, current, private = (
            verifier.snapshot_structure(ref.state) for ref in (base, target, source)
        )
        for path in sorted(paths):
            before, onto, change = (
                entries.get(path) for entries in (original, current, private)
            )
            require(
                all(
                    entry is None or entry.kind == "file"
                    for entry in (before, onto, change)
                ),
                Code.UNSUPPORTED,
                f"carry needs an individual file, or a file deletion: {b'/'.join(path)!r}",
            )
            try:
                merged, entry = _merge_file(
                    verifier, before, onto, change, frames, counter, path
                )
            except BudgetExceeded:
                merged, entry = False, None
            require(
                not merged or path not in choices,
                Code.INVALID_CONTENT,
                "choose a side only for an unresolved file",
            )
            if not merged:
                if path not in choices:
                    conflicts.append(path)
                    continue
                entry = change if choices[path] else onto
            if entry is None:
                current.pop(path, None)
                continue
            for depth in range(1, len(path)):
                parent = path[:depth]
                require(
                    parent not in current or current[parent].kind == "directory",
                    Code.UNSUPPORTED,
                    f"carry would replace the parent of {b'/'.join(path)!r}",
                )
                current.setdefault(parent, content.Entry("directory"))
            current[path] = entry
        if conflicts:
            return Carry(base, None, {}, tuple(conflicts))
        state, trees = _assemble(current)
        frames.update(trees)
    return Carry(base, state, frames, ())
