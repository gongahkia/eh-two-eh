"""Isolated V2 candidate signing and receipt with explicit authority and scope."""

import hashlib
from dataclasses import dataclass
from enum import IntEnum
from itertools import pairwise

from . import codec, content
from .authority_bundle import (
    AuthorityBundle,
    AuthorityCheckpoint,
    EpochId,
    Permission,
    verify_authority_extension,
)
from .composition import Path, valid_path
from .errors import Code, ContentError, require
from .identities import Identity, RecordId, RepositoryId, SnapshotId
from .public_projection import Resolver, changed_scope
from .publication_preview import SavedPublicationPreview
from .signing_provider import ExternalEd25519Signer, verify_ed25519
from .snapshot_packet import (
    SnapshotPacket,
    read_snapshot_basis,
    verify_compact_snapshot_packet,
    verify_snapshot_packet,
)

_DOMAIN = b"yeokcham/reference/candidate/v2\0"
_MAX_BODY = 2 * 1024 * 1024


class TopicId(Identity):
    size = 16


class BasisKind(IntEnum):
    ACCEPTED = 0
    REVISION = 1


@dataclass(frozen=True)
class VerifiedBasis:
    repository: RepositoryId
    kind: BasisKind
    record: RecordId
    state: SnapshotId


@dataclass(frozen=True)
class CandidateIntent:
    repository: RepositoryId
    topic: TopicId
    previous: RecordId | None
    basis: VerifiedBasis
    state: SnapshotId
    scope: tuple[Path, ...]
    epoch: EpochId
    author: bytes

    def signing_bytes(self) -> bytes:
        require(
            type(self.repository) is RepositoryId
            and type(self.topic) is TopicId
            and (self.previous is None or type(self.previous) is RecordId)
            and type(self.basis) is VerifiedBasis
            and self.basis.repository == self.repository
            and type(self.basis.kind) is BasisKind
            and type(self.basis.record) is RecordId
            and type(self.basis.state) is SnapshotId
            and type(self.state) is SnapshotId
            and type(self.epoch) is EpochId
            and type(self.author) is bytes
            and len(self.author) == 32,
            Code.INVALID_CONTENT,
            "exact candidate repository, basis and author required",
        )
        require(
            type(self.scope) is tuple
            and 1 <= len(self.scope) <= 16384
            and all(valid_path(path) for path in self.scope)
            and all(
                left < right and left != right[: len(left)]
                for left, right in pairwise(self.scope)
            )
            and sum(len(part) for path in self.scope for part in path) <= _MAX_BODY,
            Code.INVALID_CONTENT,
            "candidate scope must be canonical and bounded",
        )
        body = codec.encode(
            [
                2,
                self.repository.raw,
                self.topic.raw,
                None if self.previous is None else self.previous.raw,
                [int(self.basis.kind), self.basis.record.raw, self.basis.state.raw],
                self.state.raw,
                [list(path) for path in self.scope],
                self.epoch.raw,
                self.author,
            ]
        )
        require(
            len(body) <= _MAX_BODY,
            Code.RESOURCE_LIMIT,
            "reference candidate byte budget",
        )
        return _DOMAIN + body

    @classmethod
    def parse(cls, raw: bytes) -> "CandidateIntent":
        require(
            raw.startswith(_DOMAIN),
            Code.UNSUPPORTED,
            "reference candidate signing domain",
        )
        fields = codec.decode(raw[len(_DOMAIN) :], max_bytes=_MAX_BODY, max_depth=5)
        version, repo, topic, previous, basis, state, scope, epoch, author = (
            content.array(fields, 9)
        )
        require(
            type(version) is int and version == 2,
            Code.UNSUPPORTED,
            "reference candidate version",
        )
        kind, parent, basis_state = content.array(basis, 3)
        if type(kind) is not int or kind not in (0, 1) or type(scope) is not list:
            raise ContentError(
                Code.INVALID_CONTENT, "unsupported reference basis or scope"
            )
        repository = RepositoryId(content.reference(repo))
        if type(topic) is not bytes or len(topic) != 16:
            raise ContentError(Code.INVALID_CONTENT, "reference Topic identity")
        paths = []
        for path in scope:
            if type(path) is not list or not all(type(part) is bytes for part in path):
                raise ContentError(
                    Code.INVALID_CONTENT, "reference path component type"
                )
            paths.append(tuple(part for part in path if isinstance(part, bytes)))
        result = cls(
            repository,
            TopicId(topic),
            None if previous is None else RecordId(content.reference(previous)),
            VerifiedBasis(
                repository,
                BasisKind(kind),
                RecordId(content.reference(parent)),
                SnapshotId(content.reference(basis_state)),
            ),
            SnapshotId(content.reference(state)),
            tuple(paths),
            EpochId(content.reference(epoch)),
            content.reference(author),
        )
        require(
            result.signing_bytes() == raw,
            Code.NONCANONICAL,
            "reference candidate intent bytes",
        )
        return result


@dataclass(frozen=True)
class SignedCandidate:
    intent: CandidateIntent
    signature: bytes

    def encode(self) -> bytes:
        require(
            type(self.signature) is bytes and len(self.signature) == 64,
            Code.INVALID_CONTENT,
            "candidate signature width",
        )
        return codec.encode([self.intent.signing_bytes(), self.signature])

    @classmethod
    def decode(cls, raw: bytes) -> "SignedCandidate":
        body, signature = content.array(
            codec.decode(raw, max_bytes=_MAX_BODY + 256, max_items=3, max_depth=2), 2
        )
        if (
            type(body) is not bytes
            or type(signature) is not bytes
            or len(signature) != 64
        ):
            raise ContentError(Code.INVALID_ENCODING, "candidate envelope fields")
        return cls(CandidateIntent.parse(body), signature)

    @property
    def identity(self) -> RecordId:
        return RecordId(
            hashlib.sha256(self.intent.signing_bytes() + self.signature).digest()
        )


@dataclass(frozen=True)
class VerifiedCandidate:
    identity: RecordId
    intent: CandidateIntent
    packet: SnapshotPacket


def candidate_intent(
    preview: SavedPublicationPreview,
    *,
    topic: TopicId,
    previous: RecordId | None,
    basis: VerifiedBasis,
    authority: AuthorityBundle,
    expected_epoch: EpochId,
    author: bytes,
) -> CandidateIntent:
    require(
        preview.repository == authority.repository == basis.repository
        and preview.projection.basis == basis.state,
        Code.INTEGRITY,
        "candidate basis differs from the approved Save projection",
    )
    authority.admission_key(expected_epoch, author, Permission.PUBLISH)
    return CandidateIntent(
        preview.repository,
        topic,
        previous,
        basis,
        preview.projection.result,
        preview.projection.scope,
        expected_epoch,
        author,
    )


def sign_candidate(
    preview: SavedPublicationPreview,
    *,
    topic: TopicId,
    previous: RecordId | None,
    basis: VerifiedBasis,
    authority: AuthorityBundle,
    expected_epoch: EpochId,
    signer: ExternalEd25519Signer,
) -> SignedCandidate:
    intent = candidate_intent(
        preview,
        topic=topic,
        previous=previous,
        basis=basis,
        authority=authority,
        expected_epoch=expected_epoch,
        author=signer.public_key,
    )
    return SignedCandidate(intent, signer.sign_exact(intent.signing_bytes()))


def verify_compact_candidate_packet(
    intent: CandidateIntent, public: Resolver, packet: SnapshotPacket
) -> tuple[SnapshotPacket, dict[Path, content.Entry]]:
    baseline, objects = read_snapshot_basis(intent.basis.state, public)
    return verify_compact_snapshot_packet(
        intent.state, packet, objects, public
    ), baseline


def stage_candidate(
    candidate: SignedCandidate,
    *,
    checkpoint: AuthorityCheckpoint,
    epochs: tuple[bytes, ...],
    basis: VerifiedBasis,
    public: Resolver,
    packet: SnapshotPacket,
    predecessor: VerifiedCandidate | None = None,
    compact: bool = False,
) -> VerifiedCandidate:
    """Verify isolated receipt using an already verified predecessor, if any."""
    intent = candidate.intent
    require(
        intent.repository == checkpoint.repository and intent.basis == basis,
        Code.INTEGRITY,
        "candidate repository or direct basis changed",
    )
    require(
        (predecessor is None and intent.previous is None)
        or (
            predecessor is not None
            and intent.previous == predecessor.identity
            and predecessor.intent.repository == intent.repository
            and predecessor.intent.topic == intent.topic
        ),
        Code.INTEGRITY,
        "candidate predecessor changed",
    )
    authority = verify_authority_extension(checkpoint, epochs)
    key = authority.admission_key(intent.epoch, intent.author, Permission.PUBLISH)
    verify_ed25519(key, intent.signing_bytes(), candidate.signature)
    if compact:
        verified, baseline = verify_compact_candidate_packet(intent, public, packet)
    else:
        verified = verify_snapshot_packet(intent.state, packet)
        baseline = content.Verifier(public).snapshot(basis.state, max_file_bytes=0)
    result = content.Verifier(dict(verified.objects).get).snapshot(
        verified.state, max_file_bytes=0
    )
    require(
        changed_scope(baseline, result) == intent.scope,
        Code.INTEGRITY,
        "candidate scope differs from exact public changes",
    )
    return VerifiedCandidate(candidate.identity, intent, verified)
