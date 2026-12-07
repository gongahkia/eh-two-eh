"""Local signature envelope for accepting several exact reference records."""

from dataclasses import dataclass

from . import codec, content
from .authority_bundle import EpochId
from .candidate_reference import BasisKind, VerifiedBasis
from .composition import Path, valid_path
from .errors import Code, ContentError, require
from .identities import RecordId, RepositoryId, SnapshotId
from .reference_composition import LIMITS, exact_selection
from .reference_conflict import MAX_CHOICES, ProposalChoice

_DOMAIN = b"yeokcham/reference/composed-acceptance/v2\0"
_RESOLVED_DOMAIN = b"yeokcham/reference/resolved-acceptance/v2\0"
MAX_BYTES = 4096


@dataclass(frozen=True)
class ComposedIntent:
    parent: VerifiedBasis
    selected: tuple[RecordId, ...]
    result: SnapshotId
    epoch: EpochId
    author: bytes
    review_context: RecordId | None = None
    choices: tuple[ProposalChoice, ...] = ()

    def choice_requests(self) -> tuple[tuple[Path, RecordId], ...]:
        return tuple((choice.path, choice.record) for choice in self.choices)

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
        if self.choices:
            require(
                len(self.choices) <= MAX_CHOICES,
                Code.RESOURCE_LIMIT,
                "proposal choice budget",
            )
            before: Path = ()
            for choice in self.choices:
                require(
                    valid_path(choice.path)
                    and before < choice.path
                    and len(choice.path) <= LIMITS.path_depth
                    and choice.record in self.selected,
                    Code.INVALID_CONTENT,
                    "invalid exact proposal choice",
                )
                before = choice.path
            fields.append([choice.fields() for choice in self.choices])
        if self.review_context is not None:
            fields.append(self.review_context.raw)
        domain = _RESOLVED_DOMAIN if self.choices else _DOMAIN
        raw = domain + codec.encode(fields)
        if self.choices:
            # reserve the review cut and signature when sizing an unsigned proposal
            reviewed = (
                raw
                if self.review_context is not None
                else domain + codec.encode([*fields, bytes(32)])
            )
            require(
                len(codec.encode([reviewed, bytes(64)])) <= MAX_BYTES,
                Code.RESOURCE_LIMIT,
                "resolved acceptance signing budget",
            )
        return raw

    @classmethod
    def decode_if_composed(cls, wire: bytes) -> "ComposedIntent | None":
        return (
            cls.decode(wire) if wire.startswith((_DOMAIN, _RESOLVED_DOMAIN)) else None
        )

    @classmethod
    def decode(cls, wire: bytes) -> "ComposedIntent":
        resolved = wire.startswith(_RESOLVED_DOMAIN)
        domain = _RESOLVED_DOMAIN if resolved else _DOMAIN
        require(wire.startswith(domain), Code.UNSUPPORTED, "composed acceptance domain")
        fields = codec.decode(
            wire[len(domain) :],
            max_bytes=MAX_BYTES,
            max_items=18000 if resolved else LIMITS.selected + 10,
            max_depth=5 if resolved else 3,
        )
        required = 9 if resolved else 8
        if type(fields) is not list or len(fields) not in (required, required + 1):
            raise ContentError(Code.INVALID_ENCODING, "composed acceptance fields")
        version, repo, parent, baseline, selected, result, epoch, author = fields[:8]
        require(type(selected) is list, Code.INVALID_CONTENT, "composed selectors")
        assert isinstance(selected, list)
        choices = []
        if resolved:
            entries = fields[8]
            if type(entries) is not list or not 1 <= len(entries) <= MAX_CHOICES:
                raise ContentError(Code.INVALID_ENCODING, "resolved choice fields")
            for entry in entries:
                path, record, context = content.array(entry, 3)
                if type(path) is not list or any(
                    type(part) is not bytes for part in path
                ):
                    raise ContentError(Code.INVALID_ENCODING, "resolved choice path")
                choices.append(
                    ProposalChoice(
                        tuple(part for part in path if isinstance(part, bytes)),
                        RecordId(content.reference(record)),
                        RecordId(content.reference(context)),
                    )
                )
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
            None
            if len(fields) == required
            else RecordId(content.reference(fields[-1])),
            tuple(choices),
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
        require(
            not self.intent.choices or self.intent.review_context is not None,
            Code.INVALID_CONTENT,
            "resolved acceptance requires an exact review cut",
        )
        return codec.encode([self.intent.signing_bytes(), self.signature])

    @classmethod
    def decode_if_composed(cls, raw: bytes) -> "SignedComposition | None":
        wire, signature = content.array(
            codec.decode(raw, max_bytes=MAX_BYTES, max_items=3, max_depth=2), 2
        )
        if type(wire) is not bytes:
            return None
        intent = ComposedIntent.decode_if_composed(wire)
        if intent is None:
            return None
        require(
            type(signature) is bytes and len(signature) == 64,
            Code.INVALID_ENCODING,
            "composed signature field",
        )
        require(
            not intent.choices or intent.review_context is not None,
            Code.INVALID_ENCODING,
            "resolved acceptance requires an exact review cut",
        )
        assert type(signature) is bytes
        return cls(intent, signature)
