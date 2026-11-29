"""Recover a reference archive epoch key with a separately held recovery key."""

import os
import secrets

from . import codec
from .archive_crypto import (
    AccountId,
    ArchiveBlobKind,
    ArchiveEpochId,
    ArchiveScope,
    _key,
    open_archive_blob,
    seal_archive_blob,
)
from .attachment_control import _component
from .errors import Code, require
from .identities import RepositoryId
from .object_files import private_stat
from .observation import _fd, _stamp

_MAX_KEY_FILE = 128
_KEY_FORMAT = b"yeokcham-recovery"


def _recovery_scope(scope: ArchiveScope) -> None:
    require(
        type(scope) is ArchiveScope
        and scope.kind is ArchiveBlobKind.RECOVERY_KEY
        and type(scope.account) is AccountId
        and type(scope.repository) is RepositoryId
        and type(scope.epoch) is ArchiveEpochId,
        Code.INVALID_CONTENT,
        "exact archive recovery key scope required",
    )


def load_recovery_key(directory: int, name: bytes, scope: ArchiveScope) -> bytes:
    """Read one account- and repository-bound key from an operator-held directory."""
    _recovery_scope(scope)
    private_stat(directory, directory=True)
    name = _component(name, first=True)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    with _fd(os.open(name, flags, dir_fd=directory)) as fd:
        private_stat(fd, directory=False)
        before = _stamp(os.fstat(fd))
        require(
            before.links == 1 and 0 < before.size <= _MAX_KEY_FILE,
            Code.INTEGRITY,
            "invalid recovery key file",
        )
        with os.fdopen(os.dup(fd), "rb") as stream:
            raw = stream.read(_MAX_KEY_FILE + 1)
        current = os.stat(name, dir_fd=directory, follow_symlinks=False)
        require(
            len(raw) == before.size
            and before == _stamp(os.fstat(fd)) == _stamp(current),
            Code.INTEGRITY,
            "recovery key file changed",
        )
    record = codec.decode(raw, max_bytes=_MAX_KEY_FILE, max_items=8, max_depth=2)
    require(
        isinstance(record, list)
        and len(record) == 4
        and record[:3] == [_KEY_FORMAT, scope.account.raw, scope.repository.raw],
        Code.INTEGRITY,
        "recovery key account or repository differs",
    )
    assert isinstance(record, list)
    key = record[3]
    require(
        isinstance(key, bytes) and len(key) == 32,
        Code.INTEGRITY,
        "invalid recovery key",
    )
    assert isinstance(key, bytes)
    return key


def provision_recovery_key(directory: int, name: bytes, scope: ArchiveScope) -> bytes:
    """Generate once, publish without replacement, and replay by the same name."""
    try:
        key = load_recovery_key(directory, name, scope)
    except FileNotFoundError:
        key = secrets.token_bytes(32)
        raw = codec.encode([_KEY_FORMAT, scope.account.raw, scope.repository.raw, key])
        with _fd(
            os.open(
                b".", os.O_WRONLY | os.O_TMPFILE | os.O_CLOEXEC, 0o600, dir_fd=directory
            )
        ) as fd:
            with os.fdopen(os.dup(fd), "wb") as stream:
                stream.write(raw)
            private_stat(fd, directory=False)
            os.fsync(fd)
            try:
                os.link(
                    f"/proc/self/fd/{fd}",
                    name,
                    dst_dir_fd=directory,
                    follow_symlinks=True,
                )
            except FileExistsError:
                pass
        key = load_recovery_key(directory, name, scope)
    os.fsync(directory)
    return key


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
