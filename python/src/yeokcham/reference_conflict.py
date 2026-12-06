"""Canonical exact conflict contexts shared by reference workflow records."""

import hashlib
from dataclasses import dataclass

from . import codec
from .composition import Path
from .identities import RecordId
from .normalization import Context, OriginKey

_CONTEXT = b"yeokcham/reference/reconcile-context/v2\0"
MAX_CHOICES = 64


@dataclass(frozen=True)
class ProposalChoice:
    path: Path
    record: RecordId
    context: RecordId

    def fields(self) -> list[codec.Value]:
        return [list(self.path), self.record.raw, self.context.raw]


def context_id(context: Context) -> RecordId:
    def origin(key: OriginKey) -> list[codec.Value]:
        return [
            None if key.record is None else key.record.raw,
            key.slot,
            list(key.path),
        ]

    def paths(entries: tuple[tuple[Path, OriginKey], ...]) -> list[codec.Value]:
        return [[list(path), origin(key)] for path, key in entries]

    body: list[codec.Value] = [
        list(context.path),
        [record.raw for record in context.accepted],
        [record.raw for record in context.selected],
        [[record.raw, paths(entries)] for record, entries in context.sources],
        [
            [list(path), [origin(key) for key in keys]]
            for path, keys in context.frontiers
        ],
        paths(context.comparisons),
    ]
    return RecordId(hashlib.sha256(_CONTEXT + codec.encode(body)).digest())
