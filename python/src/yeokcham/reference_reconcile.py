"""Canonical authorizations for joining an exact set of accepted heads."""

import hashlib
from dataclasses import dataclass

from . import codec, content
from .authority_bundle import EpochId
from .composition import Path, valid_path
from .errors import Code, ContentError, require
from .identities import RecordId, RepositoryId, SnapshotId
from .normalization import Context, OriginKey
from .reference_composition import LIMITS

_DOMAIN = b"yeokcham/reference/reconcile/v2\0"
_REVIEWED_DOMAIN = b"yeokcham/reference/reconcile-reviewed/v2\0"
_CONTEXT = b"yeokcham/reference/reconcile-context/v2\0"
MAX_RECONCILE_BYTES = 65536
MAX_CHOICES = 64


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


@dataclass(frozen=True)
class HeadChoice:
    path: Path
    head: RecordId
    context: RecordId


@dataclass(frozen=True)
class ReconcileIntent:
    repository: RepositoryId
    heads: tuple[RecordId, ...]
    result: SnapshotId
    choices: tuple[HeadChoice, ...]
    epoch: EpochId
    author: bytes
    review_context: RecordId | None = None

    def signing_bytes(self) -> bytes:
        require(
            1 <= len(self.heads) <= LIMITS.fanout
            and tuple(sorted(set(self.heads), key=lambda item: item.raw)) == self.heads
            and len(self.choices) <= MAX_CHOICES
            and len(self.author) == 32,
            Code.INVALID_CONTENT,
            "invalid reconciliation scope",
        )
        before: Path = ()
        for choice in self.choices:
            require(
                before < choice.path
                and valid_path(choice.path)
                and len(choice.path) <= LIMITS.path_depth
                and choice.head in self.heads,
                Code.INVALID_CONTENT,
                "invalid exact reconciliation choice",
            )
            before = choice.path
        fields: dict[int, codec.Value] = {
            0: 2,
            1: self.repository.raw,
            2: [head.raw for head in self.heads],
            3: self.result.raw,
            4: [
                [list(choice.path), choice.head.raw, choice.context.raw]
                for choice in self.choices
            ],
            5: self.epoch.raw,
            6: self.author,
        }
        if self.review_context is not None:
            require(
                len(self.heads) > 1,
                Code.INVALID_CONTENT,
                "sole-head selection has no review cut",
            )
            fields[7] = self.review_context.raw
        raw = (
            _DOMAIN if self.review_context is None else _REVIEWED_DOMAIN
        ) + codec.encode(fields)
        require(
            len(raw) <= MAX_RECONCILE_BYTES - 80,
            Code.RESOURCE_LIMIT,
            "reconciliation signing budget",
        )
        return raw

    @classmethod
    def decode_if_reconcile(cls, wire: bytes) -> "ReconcileIntent | None":
        reviewed = wire.startswith(_REVIEWED_DOMAIN)
        domain = _REVIEWED_DOMAIN if reviewed else _DOMAIN
        if not wire.startswith(domain):
            return None
        value = codec.decode(
            wire[len(domain) :],
            max_bytes=MAX_RECONCILE_BYTES,
            max_items=18000,
            max_depth=5,
        )
        if type(value) is not dict or tuple(value) != tuple(
            range(8 if reviewed else 7)
        ):
            raise ContentError(Code.INVALID_ENCODING, "reconciliation fields")
        heads, entries = value[2], value[4]
        if (
            type(heads) is not list
            or type(entries) is not list
            or len(entries) > MAX_CHOICES
        ):
            raise ContentError(
                Code.INVALID_ENCODING, "reconciliation head or choice fields"
            )
        choices = []
        for entry in entries:
            path, head, context = content.array(entry, 3)
            if type(path) is not list or any(type(part) is not bytes for part in path):
                raise ContentError(Code.INVALID_ENCODING, "reconciliation path fields")
            choices.append(
                HeadChoice(
                    tuple(part for part in path if isinstance(part, bytes)),
                    RecordId(content.reference(head)),
                    RecordId(content.reference(context)),
                )
            )
        intent = cls(
            RepositoryId(content.reference(value[1])),
            tuple(RecordId(content.reference(head)) for head in heads),
            SnapshotId(content.reference(value[3])),
            tuple(choices),
            EpochId(content.reference(value[5])),
            content.reference(value[6]),
            RecordId(content.reference(value[7])) if reviewed else None,
        )
        require(
            intent.signing_bytes() == wire,
            Code.NONCANONICAL,
            "reconciliation intent bytes",
        )
        return intent


@dataclass(frozen=True)
class SignedReconciliation:
    intent: ReconcileIntent
    signature: bytes

    def encode(self) -> bytes:
        require(
            type(self.signature) is bytes and len(self.signature) == 64,
            Code.INVALID_CONTENT,
            "reconciliation signature width",
        )
        return codec.encode([self.intent.signing_bytes(), self.signature])

    @classmethod
    def decode_if_reconcile(cls, raw: bytes) -> "SignedReconciliation | None":
        wire, signature = content.array(
            codec.decode(raw, max_bytes=MAX_RECONCILE_BYTES, max_items=3, max_depth=2),
            2,
        )
        intent = (
            ReconcileIntent.decode_if_reconcile(wire)
            if isinstance(wire, bytes)
            else None
        )
        if intent is None:
            return None
        if type(signature) is not bytes or len(signature) != 64:
            raise ContentError(Code.INVALID_ENCODING, "reconciliation signature")
        return cls(intent, signature)
