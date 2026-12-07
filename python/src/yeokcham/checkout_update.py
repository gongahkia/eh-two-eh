"""Exact three-way checkout updates using the private file merge rules."""

import hashlib
from dataclasses import dataclass

from . import codec, content
from .composition import valid_path
from .errors import Code, ContentError, require
from .identities import SnapshotId, StoredObjectId
from .normalization_budget import BudgetExceeded, Counter, Limits
from .observation import RawPath
from .private_store import Resolver
from .public_projection import _assemble
from .restore_plan_intent import UpdateChoices

type Entries = dict[RawPath, content.Entry]

_CHOICE_BYTES = 65536


def choice_wire(choices: UpdateChoices) -> bytes:
    require(
        len(choices) <= 1000
        and len({path for path, _ in choices}) == len(choices)
        and all(
            valid_path(path) and type(private) is bool for path, private in choices
        ),
        Code.INVALID_CONTENT,
        "choose one side per exact conflicting file",
    )
    value = codec.encode([[list(path), private] for path, private in sorted(choices)])
    require(
        len(value) <= _CHOICE_BYTES, Code.RESOURCE_LIMIT, "update choice byte limit"
    )
    return value


def decode_choices(wire: bytes) -> UpdateChoices:
    raw = codec.decode(
        wire, max_bytes=_CHOICE_BYTES, max_depth=4, max_items=_CHOICE_BYTES
    )
    if not isinstance(raw, list):
        raise ContentError(Code.INVALID_ENCODING, "invalid update choices")
    choices = []
    for row in raw:
        path, private = content.array(row, 2)
        if (
            not isinstance(path, list)
            or any(type(part) is not bytes for part in path)
            or type(private) is not bool
        ):
            raise ContentError(Code.INVALID_ENCODING, "invalid update file choice")
        choices.append(
            (tuple(part for part in path if isinstance(part, bytes)), private)
        )
    result = tuple(choices)
    require(choice_wire(result) == wire, Code.NONCANONICAL, "update choice order")
    return result


def choice_identity(wire: bytes) -> bytes:
    return hashlib.sha256(b"yeokcham/checkout-update-choices/v1\0" + wire).digest()


def changed_paths(before: Entries, after: Entries) -> tuple[RawPath, ...]:
    return tuple(
        path
        for path in sorted(before.keys() | after.keys())
        if before.get(path) != after.get(path)
    )


class UpdateConflicts(Exception):
    def __init__(
        self,
        team: tuple[RawPath, ...],
        private: tuple[RawPath, ...],
        conflicts: tuple[RawPath, ...],
    ):
        super().__init__(
            "resolve the overlapping checkout edits before applying this update"
        )
        self.team = team
        self.private = private
        self.conflicts = conflicts


@dataclass(frozen=True)
class UpdateMerge:
    state: SnapshotId
    frames: dict[StoredObjectId, bytes]


def merge_update(
    base: SnapshotId,
    team: SnapshotId,
    private: SnapshotId,
    resolve: Resolver,
    choices: UpdateChoices,
) -> UpdateMerge:
    """Merge every compatible private edit and require a side for competing files."""
    from .private_carry import _merge_file

    verifier = content.Verifier(resolve)
    original, incoming, working = map(
        verifier.snapshot_structure, (base, team, private)
    )
    frames: dict[StoredObjectId, bytes] = {}
    counter = Counter(Limits())
    selected = dict(choices)
    result: Entries = {}
    conflicts = []
    for path in sorted(original.keys() | incoming.keys() | working.keys()):
        before, current, local = (
            entries.get(path) for entries in (original, incoming, working)
        )
        try:
            merged, entry = _merge_file(
                verifier, before, current, local, frames, counter, path
            )
        except BudgetExceeded:
            merged, entry = False, None
        if merged:
            require(
                path not in selected,
                Code.INVALID_CONTENT,
                "choose a side only for a conflicting file",
            )
        elif any(
            member is not None and member.kind == "directory"
            for member in (before, current, local)
        ):
            _layout_conflict(path)
        elif path in selected:
            entry = local if selected.pop(path) else current
        else:
            conflicts.append(path)
            continue
        if entry is not None:
            result[path] = entry
    require(
        not selected, Code.INVALID_CONTENT, "choose a side only for a conflicting file"
    )
    if conflicts:
        raise UpdateConflicts(
            changed_paths(original, incoming),
            changed_paths(original, working),
            tuple(conflicts),
        )
    for path in result:
        if len(path) > 1:
            parent = result.get(path[:-1])
            if parent is None or parent.kind != "directory":
                _layout_conflict(path[:-1])
    state, trees = _assemble(result)
    frames.update(trees)
    return UpdateMerge(state, frames)


def _layout_conflict(path: RawPath) -> None:
    raise ContentError(
        Code.UNSUPPORTED,
        f"Directory changes overlap at {b'/'.join(path)!r}. Open the team record in a separate checkout to resolve the layout.",
    )
