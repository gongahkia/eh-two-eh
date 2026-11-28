"""Local signature envelope for accepting several exact reference records."""

from dataclasses import dataclass

from . import codec, content
from .authority_bundle import EpochId
from .candidate_reference import BasisKind, VerifiedBasis
from .errors import Code, ContentError, require
from .identities import RecordId, RepositoryId, SnapshotId
from .reference_composition import LIMITS, exact_selection

_DOMAIN = b"yeokcham/reference/composed-acceptance/v2\0"
MAX_BYTES = 4096


@dataclass(frozen=True)
class ComposedIntent:
    parent: VerifiedBasis
    selected: tuple[RecordId, ...]
    result: SnapshotId
    epoch: EpochId
    author: bytes
    review_context: RecordId | None = None

    def signing_bytes(self) -> bytes:
        require(
            self.parent.kind is BasisKind.ACCEPTED
            and 2 <= len(self.selected)
            and self.selected == exact_selection(self.selected)
            and type(self.author) is bytes
            and len(self.author) == 32,
            Code.INVALID_CONTENT,
            "composed acceptance fields",
        )
        fields: list[codec.Value] = [
            2,
            self.parent.repository.raw,
            self.parent.record.raw,
            self.parent.state.raw,
            [item.raw for item in self.selected],
            self.result.raw,
            self.epoch.raw,
            self.author,
        ]
        if self.review_context is not None:
            fields.append(self.review_context.raw)
        return _DOMAIN + codec.encode(fields)

    @classmethod
    def decode_if_composed(cls, wire: bytes) -> "ComposedIntent | None":
        return cls.decode(wire) if wire.startswith(_DOMAIN) else None

    @classmethod
    def decode(cls, wire: bytes) -> "ComposedIntent":
        require(
            wire.startswith(_DOMAIN), Code.UNSUPPORTED, "composed acceptance domain"
        )
        fields = codec.decode(
            wire[len(_DOMAIN) :],
            max_bytes=MAX_BYTES,
            max_items=LIMITS.selected + 10,
            max_depth=3,
        )
        if type(fields) is not list or len(fields) not in (8, 9):
            raise ContentError(Code.INVALID_ENCODING, "composed acceptance fields")
        version, repo, parent, baseline, selected, result, epoch, author = fields[:8]
        require(type(selected) is list, Code.INVALID_CONTENT, "composed selectors")
        assert isinstance(selected, list)
        intent = cls(
            VerifiedBasis(
                RepositoryId(content.reference(repo)),
                BasisKind.ACCEPTED,
                RecordId(content.reference(parent)),
                SnapshotId(content.reference(baseline)),
            ),
            tuple(RecordId(content.reference(item)) for item in selected),
            SnapshotId(content.reference(result)),
            EpochId(content.reference(epoch)),
            content.reference(author),
            None if len(fields) == 8 else RecordId(content.reference(fields[8])),
        )
        require(
            type(version) is int and version == 2 and intent.signing_bytes() == wire,
            Code.NONCANONICAL,
            "composed acceptance bytes",
        )
        return intent


@dataclass(frozen=True)
class SignedComposition:
    intent: ComposedIntent
    signature: bytes

    def encode(self) -> bytes:
        require(
            type(self.signature) is bytes and len(self.signature) == 64,
            Code.INVALID_CONTENT,
            "composed signature width",
        )
        return codec.encode([self.intent.signing_bytes(), self.signature])

    @classmethod
    def decode_if_composed(cls, raw: bytes) -> "SignedComposition | None":
        wire, signature = content.array(
            codec.decode(raw, max_bytes=MAX_BYTES, max_items=3, max_depth=2), 2
        )
        if type(wire) is not bytes or not wire.startswith(_DOMAIN):
            return None
        require(
            type(signature) is bytes and len(signature) == 64,
            Code.INVALID_ENCODING,
            "composed signature field",
        )
        assert type(signature) is bytes
        return cls(ComposedIntent.decode(wire), signature)
