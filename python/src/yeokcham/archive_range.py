"""Authenticated bounds for a standalone segment of private Save history."""

from collections.abc import Iterable
from dataclasses import dataclass

from . import archive_limits, codec, content
from .errors import Code, require
from .identities import CaptureId, RepositoryId, WorkspaceId

CATALOG_VERSION = 5
_PREFIX = b"YEOKCHAM-SAVE-RANGE\n"


@dataclass(frozen=True)
class SaveRange:
    space: WorkspaceId
    first: int
    last: int

    def __post_init__(self) -> None:
        require(
            type(self.first) is int
            and type(self.last) is int
            and 0 <= self.first <= self.last < 2**63,
            Code.INVALID_CONTENT,
            "Save range needs inclusive numbers in ascending order",
        )
        require(
            self.last - self.first < archive_limits.SAVES,
            Code.RESOURCE_LIMIT,
            f"Select at most {archive_limits.SAVES:,} Saves per archive.",
        )

    def encode(self, repository: RepositoryId) -> bytes:
        return _PREFIX + codec.encode(
            [repository.raw, self.space.raw, self.first, self.last]
        )

    def fields(self) -> dict[str, str | int]:
        return {"space": self.space.hex(), "first": self.first, "last": self.last}

    def matches(self, captures: Iterable[CaptureId]) -> bool:
        return all(
            capture == CaptureId(self.space, sequence)
            for capture, sequence in zip(
                captures, range(self.first, self.last + 1), strict=True
            )
        )


def read_range(
    raw: bytes, repository: RepositoryId, captures: tuple[CaptureId, ...]
) -> SaveRange:
    require(
        len(raw) <= 128 and raw.startswith(_PREFIX),
        Code.INTEGRITY,
        "invalid archived Save range metadata",
    )
    repo, space, first, last = content.array(codec.decode(raw[len(_PREFIX) :]), 4)
    require(
        repo == repository.raw
        and isinstance(space, bytes)
        and len(space) == 16
        and type(first) is int
        and type(last) is int,
        Code.INTEGRITY,
        "invalid archived Save range fields",
    )
    assert isinstance(space, bytes) and isinstance(first, int) and isinstance(last, int)
    selection = SaveRange(WorkspaceId(space), first, last)
    require(
        len(captures) == last - first + 1 and selection.matches(captures),
        Code.INTEGRITY,
        "archived Save inventory differs from its range",
    )
    return selection


def is_range(raw: bytes) -> bool:
    return raw.startswith(_PREFIX)
