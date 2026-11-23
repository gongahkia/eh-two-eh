"""Recover a reference archive epoch key with a separately held recovery key."""

from .archive_crypto import (
    ArchiveBlobKind,
    ArchiveScope,
    _key,
    open_archive_blob,
    seal_archive_blob,
)
from .errors import Code, require


def _recovery_scope(scope: ArchiveScope) -> None:
    require(
        type(scope) is ArchiveScope and scope.kind is ArchiveBlobKind.RECOVERY_KEY,
        Code.INVALID_CONTENT,
        "exact archive recovery key scope required",
    )


def wrap_epoch_key(scope: ArchiveScope, recovery_key: bytes, epoch_key: bytes) -> bytes:
    """Seal an epoch key under independently generated recovery key bytes."""
    _recovery_scope(scope)
    _key(epoch_key)
    require(
        recovery_key != epoch_key,
        Code.INVALID_CONTENT,
        "distinct archive recovery key required",
    )
    return seal_archive_blob(scope, recovery_key, epoch_key)


def recover_epoch_key(
    scope: ArchiveScope, recovery_key: bytes, wrapped: bytes
) -> bytes:
    """Verify the exact account, repository, epoch and recovery purpose."""
    _recovery_scope(scope)
    require(
        type(wrapped) is bytes and len(wrapped) <= 512,
        Code.RESOURCE_LIMIT,
        "wrapped archive recovery key byte limit",
    )
    epoch_key = open_archive_blob(scope, recovery_key, wrapped)
    _key(epoch_key)
    return epoch_key
