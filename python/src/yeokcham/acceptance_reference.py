"""Qualify explicit acceptance of one directly based, verified candidate."""

from dataclasses import dataclass

from . import codec
from .authority_bundle import (
    AuthorityBundle,
    AuthorityCheckpoint,
    EpochId,
    Permission,
    verify_authority_extension,
)
from .candidate_reference import BasisKind, VerifiedBasis, VerifiedCandidate
from .errors import Code, require
from .identities import RecordId, SnapshotId
from .signing_provider import ExternalEd25519Signer, verify_ed25519

_DOMAIN = b"yeokcham/reference/direct-acceptance/v2\0"


@dataclass(frozen=True)
class AcceptanceIntent:
    parent: VerifiedBasis
    selected: RecordId
    result: SnapshotId
    epoch: EpochId
    author: bytes

    def signing_bytes(self) -> bytes:
        return _DOMAIN + codec.encode(
            [
                2,
                self.parent.repository.raw,
                self.parent.record.raw,
                self.parent.state.raw,
                self.selected.raw,
                self.result.raw,
                self.epoch.raw,
                self.author,
            ]
        )


@dataclass(frozen=True)
class SignedAcceptance:
    intent: AcceptanceIntent
    signature: bytes


def _intent(
    current: VerifiedBasis,
    selected: VerifiedCandidate,
    authority: AuthorityBundle,
    epoch: EpochId,
    author: bytes,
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
        current, selected.identity, selected.intent.state, epoch, author
    )


def sign_acceptance(
    *,
    current: VerifiedBasis,
    selected: VerifiedCandidate,
    authority: AuthorityBundle,
    expected_epoch: EpochId,
    signer: ExternalEd25519Signer,
) -> SignedAcceptance:
    intent = _intent(current, selected, authority, expected_epoch, signer.public_key)
    return SignedAcceptance(intent, signer.sign_exact(intent.signing_bytes()))


def verify_acceptance(
    signed: SignedAcceptance,
    *,
    current: VerifiedBasis,
    selected: VerifiedCandidate,
    checkpoint: AuthorityCheckpoint,
    epochs: tuple[bytes, ...],
) -> AcceptanceIntent:
    authority = verify_authority_extension(checkpoint, epochs)
    exact = _intent(
        current, selected, authority, signed.intent.epoch, signed.intent.author
    )
    require(
        signed.intent == exact,
        Code.INTEGRITY,
        "signed acceptance differs from the exact selected candidate and accepted parent",
    )
    verify_ed25519(exact.author, exact.signing_bytes(), signed.signature)
    return exact
