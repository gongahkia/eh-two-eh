"""Qualify explicit acceptance of one directly based, verified candidate."""

from dataclasses import dataclass

from . import codec, content
from .authority_bundle import (
    AuthorityBundle,
    AuthorityCheckpoint,
    EpochId,
    Permission,
    verify_authority_extension,
)
from .candidate_reference import BasisKind, VerifiedBasis, VerifiedCandidate
from .errors import Code, ContentError, require
from .identities import RecordId, RepositoryId, SnapshotId
from .signing_provider import ExternalEd25519Signer, verify_ed25519

_DOMAIN = b"yeokcham/reference/direct-acceptance/v2\0"


@dataclass(frozen=True)
class AcceptanceIntent:
    parent: VerifiedBasis
    selected: RecordId
    result: SnapshotId
    epoch: EpochId
    author: bytes
    review_context: RecordId | None = None

    def signing_bytes(self) -> bytes:
        fields: list[codec.Value] = [
            2,
            self.parent.repository.raw,
            self.parent.record.raw,
            self.parent.state.raw,
            self.selected.raw,
            self.result.raw,
            self.epoch.raw,
            self.author,
        ]
        if self.review_context is not None:
            fields.append(self.review_context.raw)
        return _DOMAIN + codec.encode(fields)

    @classmethod
    def decode(cls, wire: bytes) -> "AcceptanceIntent":
        require(
            wire.startswith(_DOMAIN), Code.UNSUPPORTED, "reference acceptance domain"
        )
        fields = codec.decode(
            wire[len(_DOMAIN) :], max_bytes=1024, max_items=10, max_depth=2
        )
        if type(fields) is not list or len(fields) not in (8, 9):
            raise ContentError(Code.INVALID_ENCODING, "reference acceptance fields")
        version, repository, parent, baseline, selected, result, epoch, author = fields[
            :8
        ]
        basis = VerifiedBasis(
            RepositoryId(content.reference(repository)),
            BasisKind.ACCEPTED,
            RecordId(content.reference(parent)),
            SnapshotId(content.reference(baseline)),
        )
        intent = cls(
            basis,
            RecordId(content.reference(selected)),
            SnapshotId(content.reference(result)),
            EpochId(content.reference(epoch)),
            content.reference(author),
            None if len(fields) == 8 else RecordId(content.reference(fields[8])),
        )
        require(
            type(version) is int and version == 2 and intent.signing_bytes() == wire,
            Code.NONCANONICAL,
            "reference acceptance bytes",
        )
        return intent


@dataclass(frozen=True)
class SignedAcceptance:
    intent: AcceptanceIntent
    signature: bytes

    def encode(self) -> bytes:
        require(
            type(self.signature) is bytes and len(self.signature) == 64,
            Code.INVALID_CONTENT,
            "acceptance signature width",
        )
        return codec.encode([self.intent.signing_bytes(), self.signature])

    @classmethod
    def decode(cls, raw: bytes) -> "SignedAcceptance":
        wire, signature = content.array(
            codec.decode(raw, max_bytes=1024, max_items=3, max_depth=2), 2
        )
        if (
            type(wire) is not bytes
            or type(signature) is not bytes
            or len(signature) != 64
        ):
            raise ContentError(Code.INVALID_ENCODING, "acceptance envelope fields")
        return cls(AcceptanceIntent.decode(wire), signature)


def _intent(
    current: VerifiedBasis,
    selected: VerifiedCandidate,
    authority: AuthorityBundle,
    epoch: EpochId,
    author: bytes,
    review_context: RecordId | None,
) -> AcceptanceIntent:
    require(
        current.kind is BasisKind.ACCEPTED
        and current.repository == authority.repository == selected.intent.repository
        and selected.intent.basis == current
        and selected.packet.state == selected.intent.state,
        Code.INTEGRITY,
        "acceptance requires a verified candidate directly based on the exact accepted State",
    )
    authority.admission_key(epoch, author, Permission.ACCEPT)
    return AcceptanceIntent(
        current, selected.identity, selected.intent.state, epoch, author, review_context
    )


def sign_acceptance(
    *,
    current: VerifiedBasis,
    selected: VerifiedCandidate,
    authority: AuthorityBundle,
    expected_epoch: EpochId,
    signer: ExternalEd25519Signer,
    review_context: RecordId | None = None,
) -> SignedAcceptance:
    intent = _intent(
        current, selected, authority, expected_epoch, signer.public_key, review_context
    )
    return SignedAcceptance(intent, signer.sign_exact(intent.signing_bytes()))


def verify_acceptance(
    signed: SignedAcceptance,
    *,
    current: VerifiedBasis,
    selected: VerifiedCandidate,
    checkpoint: AuthorityCheckpoint,
    epochs: tuple[bytes, ...],
    review_context: RecordId | None = None,
) -> AcceptanceIntent:
    authority = verify_authority_extension(checkpoint, epochs)
    exact = _intent(
        current,
        selected,
        authority,
        signed.intent.epoch,
        signed.intent.author,
        review_context,
    )
    require(
        signed.intent == exact,
        Code.INTEGRITY,
        "signed acceptance differs from the exact selected candidate and accepted parent",
    )
    verify_ed25519(exact.author, exact.signing_bytes(), signed.signature)
    return exact
