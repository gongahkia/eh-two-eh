"""Authenticate the first public basis of an operator-managed reference store."""

from dataclasses import dataclass

from . import codec, content
from .authority_bundle import EpochId, Permission, verify_authority_bundle
from .candidate_reference import BasisKind, VerifiedBasis
from .errors import Code, require
from .identities import RecordId, RepositoryId
from .signing_provider import verify_ed25519
from .snapshot_packet import SnapshotPacket, verify_snapshot_packet

_DOMAIN = b"yeokcham/reference/bootstrap/v2\0"


def bootstrap_intent(basis: VerifiedBasis, epoch: EpochId, author: bytes) -> bytes:
    require(
        basis.kind is BasisKind.ACCEPTED and len(author) == 32,
        Code.INVALID_CONTENT,
        "bootstrap initial basis or signer",
    )
    return _DOMAIN + codec.encode(
        [2, basis.repository.raw, basis.record.raw, basis.state.raw, epoch.raw, author]
    )


@dataclass(frozen=True)
class ReferenceBootstrap:
    intent: bytes
    signature: bytes
    authority: tuple[bytes, ...]
    packet: SnapshotPacket

    def verify(
        self, repository: RepositoryId, root: bytes, record: RecordId, epoch: EpochId
    ) -> tuple[VerifiedBasis, SnapshotPacket]:
        basis = VerifiedBasis(repository, BasisKind.ACCEPTED, record, self.packet.state)
        require(
            self.intent.startswith(_DOMAIN),
            Code.UNSUPPORTED,
            "reference bootstrap domain",
        )
        fields = content.array(
            codec.decode(
                self.intent[len(_DOMAIN) :], max_bytes=512, max_items=7, max_depth=2
            ),
            6,
        )
        author = content.reference(fields[-1])
        require(
            self.intent == bootstrap_intent(basis, epoch, author),
            Code.INTEGRITY,
            "bootstrap differs from the pinned repository, record or epoch",
        )
        authority = verify_authority_bundle(
            repository=repository, trusted_root=root, records=self.authority
        )
        key = authority.admission_key(epoch, author, Permission.BRANCH)
        verify_ed25519(key, self.intent, self.signature)
        return basis, verify_snapshot_packet(basis.state, self.packet)
