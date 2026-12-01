"""The exact independently communicated pins for one governed clone."""

from dataclasses import dataclass
from typing import Self

from .authority_bundle import EpochId
from .identities import RecordId, RepositoryId


@dataclass(frozen=True)
class CloneReference:
    repository: RepositoryId
    root: bytes
    epoch: EpochId
    record: RecordId
    policy: RecordId

    def __str__(self) -> str:
        return (
            f"yc2-clone:{self.repository.hex()}:{self.root.hex()}:"
            f"{self.epoch.hex()}:{self.record.hex()}:{self.policy.hex()}"
        )

    @classmethod
    def parse(cls, value: str) -> Self:
        parts = value.split(":")
        if len(parts) != 6 or parts[0] != "yc2-clone":
            raise ValueError("expected a complete yc2-clone trust reference")
        _, repo, root, epoch, record, policy = parts
        return cls(
            RepositoryId.from_hex(repo),
            RecordId.from_hex(root).raw,
            EpochId.from_hex(epoch),
            RecordId.from_hex(record),
            RecordId.from_hex(policy),
        )
