import tempfile
from pathlib import Path

import pytest
from test_cli_backup import signer
from yeokcham.archive_crypto import (
    AccountId,
    ArchiveBlobKind,
    ArchiveEpochId,
    ArchiveScope,
    open_archive_blob,
    seal_archive_blob,
)
from yeokcham.errors import ContentError
from yeokcham.identities import RepositoryId
from yeokcham.signing_provider import verify_ed25519
from yeokcham.ssh_agent_signer import ssh_agent_signer


def test_local_agent_signs_exact_bytes():
    # Use a short socket path independent of the pytest temporary directory.
    with (
        tempfile.TemporaryDirectory(prefix="yc-", dir="/tmp") as scratch,
        signer(Path(scratch)) as (socket, public),
    ):
        key = bytes.fromhex(public)
        message = b"a portable signing request\0"
        signature = ssh_agent_signer(socket, key).sign_exact(message)
        verify_ed25519(key, message, signature)
        with pytest.raises(ContentError, match="exact input"):
            verify_ed25519(key, message + b"x", signature)


def test_archive_blob_authenticates_with_the_platform_provider():
    scope = ArchiveScope(
        AccountId(b"a" * 32),
        RepositoryId(b"r" * 32),
        ArchiveEpochId(b"e" * 32),
        ArchiveBlobKind.OBJECT,
    )
    key = b"k" * 32
    payload = b"private archive data\0"
    envelope = seal_archive_blob(scope, key, payload)
    assert open_archive_blob(scope, key, envelope) == payload
    with pytest.raises(ContentError):
        open_archive_blob(scope, b"x" * 32, envelope)
