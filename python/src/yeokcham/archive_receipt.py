"""Verify isolated archive completion receipts before authenticated readback."""

from collections.abc import Callable
from dataclasses import dataclass

from . import codec
from .archive_coverage import (
    ArchiveHistory,
    CiphertextId,
    VerifiedHistoryCoverage,
    verify_history_coverage,
)
from .archive_crypto import AccountId, ArchiveBlobKind, ArchiveEpochId, ArchiveScope
from .errors import Code, require
from .identities import RepositoryId
from .signing_provider import verify_ed25519

_DOMAIN = b"yeokcham/reference/archive-completion/v2\0"


@dataclass(frozen=True)
class ArchiveCompletion:
    scope: ArchiveScope
    generation: int
    manifest: CiphertextId

    def signing_bytes(self) -> bytes:
        scope = self.scope
        require(
            type(scope) is ArchiveScope
            and scope.kind is ArchiveBlobKind.MANIFEST
            and type(scope.account) is AccountId
            and type(scope.repository) is RepositoryId
            and type(scope.epoch) is ArchiveEpochId
            and type(self.generation) is int
            and 0 <= self.generation < 2**63
            and type(self.manifest) is CiphertextId,
            Code.INVALID_CONTENT,
            "exact completed archive manifest and generation required",
        )
        return _DOMAIN + codec.encode(
            [
                2,
                scope.account.raw,
                scope.repository.raw,
                scope.epoch.raw,
                self.generation,
                self.manifest.raw,
            ]
        )


def verify_completed_history_coverage(
    *,
    expected_completion: ArchiveCompletion,
    trusted_receipt_key: bytes,
    signature: bytes,
    key: bytes,
    expected: ArchiveHistory,
    encrypted_manifest: bytes,
    read: Callable[[CiphertextId], bytes | None],
) -> VerifiedHistoryCoverage:
    """Verify a receipt for the locally expected manifest and prove every blob."""
    verify_ed25519(trusted_receipt_key, expected_completion.signing_bytes(), signature)
    return verify_history_coverage(
        scope=expected_completion.scope,
        key=key,
        expected=expected,
        acknowledged_manifest=expected_completion.manifest,
        encrypted_manifest=encrypted_manifest,
        read=read,
    )
