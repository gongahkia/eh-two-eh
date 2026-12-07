"""Exact peer attestations of verified authority and review membership."""

from dataclasses import dataclass
from typing import Self

from . import codec
from .authority_bundle import EpochId
from .errors import Code, ContentError, require
from .identities import RecordId, RepositoryId
from .signing_provider import ExternalEd25519Signer, verify_ed25519

MAX_BYTES = 512
_DOMAIN = b"yeokcham/reference/membership-receipt/v2\0"


def _byte_field(value: codec.Value, width: int) -> bytes:
    if type(value) is not bytes or len(value) != width:
        raise ContentError(Code.INVALID_CONTENT, "invalid membership receipt field")
    return value


@dataclass(frozen=True)
class MembershipReceipt:
    repository: RepositoryId
    root: bytes
    epoch: EpochId
    policy: RecordId
    peer: bytes
    signature: bytes

    def signing_bytes(self) -> bytes:
        return _DOMAIN + self._body(
            self.repository, self.root, self.epoch, self.policy, self.peer
        )

    @staticmethod
    def _body(
        repository: RepositoryId,
        root: bytes,
        epoch: EpochId,
        policy: RecordId,
        peer: bytes,
    ) -> bytes:
        return codec.encode([2, repository.raw, root, epoch.raw, policy.raw, peer])

    def encode(self) -> bytes:
        return codec.encode([self.signing_bytes()[len(_DOMAIN) :], self.signature])

    def verify_signature(self) -> None:
        verify_ed25519(self.peer, self.signing_bytes(), self.signature)

    @classmethod
    def sign(
        cls,
        repository: RepositoryId,
        root: bytes,
        epoch: EpochId,
        policy: RecordId,
        signer: ExternalEd25519Signer,
    ) -> Self:
        peer = signer.public_key
        signature = signer.sign_exact(
            _DOMAIN + cls._body(repository, root, epoch, policy, peer)
        )
        return cls(repository, root, epoch, policy, peer, signature)

    @classmethod
    def parse(cls, raw: bytes) -> Self:
        value = codec.decode(raw, max_bytes=MAX_BYTES, max_items=3, max_depth=2)
        if type(value) is not list or len(value) != 2 or type(value[0]) is not bytes:
            raise ContentError(
                Code.INVALID_ENCODING, "invalid membership receipt envelope"
            )
        body = codec.decode(value[0], max_bytes=MAX_BYTES, max_items=7, max_depth=2)
        if type(body) is not list or len(body) != 6:
            raise ContentError(
                Code.INVALID_ENCODING, "invalid membership receipt statement"
            )
        require(
            type(body[0]) is int and body[0] == 2,
            Code.UNSUPPORTED,
            "membership receipt version",
        )
        return cls(
            RepositoryId(_byte_field(body[1], 32)),
            _byte_field(body[2], 32),
            EpochId(_byte_field(body[3], 32)),
            RecordId(_byte_field(body[4], 32)),
            _byte_field(body[5], 32),
            _byte_field(value[1], 64),
        )
