"""Exercise exact scope authentication for TC03 private archive blobs."""

from dataclasses import replace

import pytest
from yeokcham import codec
from yeokcham.archive_crypto import (
    AccountId,
    ArchiveBlobKind,
    ArchiveEpochId,
    ArchiveScope,
    open_archive_blob,
    seal_archive_blob,
)
from yeokcham.archive_recovery_key import recover_epoch_key, wrap_epoch_key
from yeokcham.errors import ContentError
from yeokcham.identities import RepositoryId

SCOPE = ArchiveScope(
    AccountId(b"a" * 32),
    RepositoryId(b"r" * 32),
    ArchiveEpochId(b"e" * 32),
    ArchiveBlobKind.MANIFEST,
)


def test_private_archive_blob_round_trip_key_epoch_and_purpose():
    key = bytes(range(32))
    payload = b"exact private archive manifest\0\xff"
    first = seal_archive_blob(SCOPE, key, payload)
    second = seal_archive_blob(SCOPE, key, payload)
    assert first != second
    for envelope in (first, second):
        assert payload not in envelope
        assert open_archive_blob(SCOPE, key, envelope) == payload
    for different_scope in (
        replace(SCOPE, account=AccountId(b"b" * 32)),
        replace(SCOPE, repository=RepositoryId(b"s" * 32)),
        replace(SCOPE, epoch=ArchiveEpochId(b"f" * 32)),
        replace(SCOPE, kind=ArchiveBlobKind.OBJECT),
    ):
        with pytest.raises(ContentError, match="scope"):
            open_archive_blob(different_scope, key, first)
    with pytest.raises(ContentError, match="authentication"):
        open_archive_blob(SCOPE, b"v" * 32, first)

    header, ciphertext = codec.decode(first)
    changed = ciphertext[:-1] + bytes([ciphertext[-1] ^ 1])
    with pytest.raises(ContentError, match="authentication"):
        open_archive_blob(SCOPE, key, codec.encode([header, changed]))
    with pytest.raises(ContentError, match="lengths"):
        open_archive_blob(SCOPE, key, codec.encode([header, ciphertext[:-1]]))
    assert open_archive_blob(SCOPE, key, seal_archive_blob(SCOPE, key, b"")) == b""


def test_wrapped_archive_key_requires_the_separate_key_and_exact_scope():
    scope = replace(SCOPE, kind=ArchiveBlobKind.RECOVERY_KEY)
    key, recovery = bytes(range(32)), bytes(range(32, 64))
    envelope = wrap_epoch_key(scope, recovery, key)
    assert key not in envelope
    assert recover_epoch_key(scope, recovery, envelope) == key
    with pytest.raises(ContentError, match="distinct archive recovery key"):
        wrap_epoch_key(scope, key, key)
    with pytest.raises(ContentError, match="archive authentication"):
        recover_epoch_key(scope, key, envelope)
    with pytest.raises(ContentError, match="recovery key scope"):
        recover_epoch_key(SCOPE, recovery, envelope)
    with pytest.raises(ContentError, match="scope or lengths"):
        recover_epoch_key(
            replace(scope, epoch=ArchiveEpochId(bytes(32))), recovery, envelope
        )
    with pytest.raises(ContentError, match="byte limit"):
        recover_epoch_key(scope, recovery, bytes(513))
    with pytest.raises(ContentError, match="32-byte archive epoch key"):
        recover_epoch_key(
            scope, recovery, seal_archive_blob(scope, recovery, b"invalid")
        )
