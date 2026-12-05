"""An exact unsigned publication handed to a signer in the same Store."""

import hashlib
from dataclasses import dataclass
from typing import Self

from .errors import Code, require
from .identities import RecordId, RepositoryId, WorkspaceId
from .private_store import _key


@dataclass(frozen=True)
class PublicationReference:
    repository: RepositoryId
    space: WorkspaceId
    key: bytes
    intent_digest: RecordId

    def __str__(self) -> str:
        return (
            f"yc2-share:{self.repository.hex()}:{self.space.hex()}:"
            f"{self.key.hex()}:{self.intent_digest.hex()}"
        )

    @classmethod
    def parse(cls, value: str) -> Self:
        parts = value.split(":")
        if len(parts) != 5 or parts[0] != "yc2-share" or len(parts[3]) > 256:
            raise ValueError("expected a complete yc2-share publication reference")
        _, repository, space, request, digest = parts
        key = bytes.fromhex(request)
        _key(key)
        reference = cls(
            RepositoryId.from_hex(repository),
            WorkspaceId.from_hex(space),
            key,
            RecordId.from_hex(digest),
        )
        if str(reference) != value:
            raise ValueError("expected a canonical yc2-share publication reference")
        return reference


def publication_digest(signing_bytes: bytes) -> RecordId:
    return RecordId(hashlib.sha256(signing_bytes).digest())


def verify_publication(signing_bytes: bytes, expected: RecordId) -> None:
    require(
        publication_digest(signing_bytes) == expected,
        Code.INTEGRITY,
        "prepared publication does not match the handed-off reference",
    )
