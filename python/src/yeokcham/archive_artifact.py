"""A durable file carrier for encrypted archive manifests and receipts."""

import hashlib
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from . import _observation_linux as linux
from . import codec
from .archive_coverage import CiphertextId, _identity
from .archive_crypto import (
    AccountId,
    ArchiveBlobKind,
    ArchiveEpochId,
    ArchiveScope,
    seal_archive_blob,
)
from .archive_receipt import ArchiveCompletion
from .archive_recovery_key import wrap_epoch_key
from .archive_workflow_store import ArchiveWorkflowStore, PreparedArchive
from .attachment_writer import _RENAME_NOREPLACE
from .errors import Code, require
from .identities import RepositoryId
from .object_files import checked_path
from .observation import _fd
from .reference_incremental_io import _DIR, _file, _write_file
from .signing_provider import ExternalEd25519Signer

_BLOB_LIMIT = 8 * 1024 * 1024 + 512


@dataclass(frozen=True)
class ArchiveArtifact:
    completion: ArchiveCompletion
    signature: bytes
    wrapped: bytes
    encrypted_manifest: bytes
    read: Callable[[CiphertextId], bytes | None]


def _bytes(directory: int, name: str, maximum: int) -> bytes:
    with _file(directory, name, maximum) as stream:
        raw = stream.read(maximum + 1)
        require(len(raw) <= maximum, Code.RESOURCE_LIMIT, "archive entry size")
        return raw


@contextmanager
def open_archive(path: Path) -> Iterator[ArchiveArtifact]:
    path = checked_path(path)
    with (
        _fd(os.open(path, _DIR)) as root,
        _fd(os.open("blobs", _DIR, dir_fd=root)) as blobs,
    ):
        raw = _bytes(root, "receipt.cbor", 1024)
        value = codec.decode(raw, max_items=10, max_depth=2)
        require(
            type(value) is list and len(value) == 8 and value[0] == 1,
            Code.INVALID_CONTENT,
            "invalid archive receipt carrier",
        )
        assert isinstance(value, list)
        _, account, repository, epoch, generation, manifest, signature, wrapped = value
        require(
            type(generation) is int
            and 0 <= generation < 2**63
            and isinstance(signature, bytes)
            and len(signature) == 64
            and isinstance(wrapped, bytes)
            and len(wrapped) <= 512,
            Code.INVALID_CONTENT,
            "invalid archive receipt fields",
        )
        assert (
            type(generation) is int
            and isinstance(signature, bytes)
            and isinstance(wrapped, bytes)
        )
        completion = ArchiveCompletion(
            ArchiveScope(
                AccountId(_identity(account)),
                RepositoryId(_identity(repository)),
                ArchiveEpochId(_identity(epoch)),
                ArchiveBlobKind.MANIFEST,
            ),
            generation,
            CiphertextId(_identity(manifest)),
        )
        require(
            raw == _receipt(completion, signature, wrapped),
            Code.NONCANONICAL,
            "archive receipt carrier form",
        )

        def read(identity: CiphertextId) -> bytes | None:
            try:
                return _bytes(blobs, identity.hex(), _BLOB_LIMIT)
            except FileNotFoundError:
                return None

        encrypted = _bytes(blobs, completion.manifest.hex(), _BLOB_LIMIT)
        yield ArchiveArtifact(completion, signature, wrapped, encrypted, read)


def _receipt(completion: ArchiveCompletion, signature: bytes, wrapped: bytes) -> bytes:
    scope = completion.scope
    return codec.encode(
        [
            1,
            scope.account.raw,
            scope.repository.raw,
            scope.epoch.raw,
            completion.generation,
            completion.manifest.raw,
            signature,
            wrapped,
        ]
    )


def write_archive(
    destination: Path,
    store: ArchiveWorkflowStore,
    prepared: PreparedArchive,
    request: bytes,
    recovery_key: bytes,
    signer: ExternalEd25519Signer,
) -> None:
    """Write a complete immutable artifact before binding a source receipt to it."""
    destination = checked_path(destination)
    if not destination.name:
        raise ValueError("backup requires a directory name")
    with _fd(os.open(destination.parent, _DIR)) as parent:
        try:
            os.stat(destination.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            os.fsync(parent)
            return
        epoch_key = os.urandom(32)
        recovery_scope = replace(prepared.scope, kind=ArchiveBlobKind.RECOVERY_KEY)
        wrapped = wrap_epoch_key(recovery_scope, recovery_key, epoch_key)
        with (
            TemporaryDirectory(
                prefix=".yeokcham-backup-", dir=f"/proc/self/fd/{parent}"
            ) as scratch,
            _fd(os.open(Path(scratch).name, _DIR, dir_fd=parent)) as stage,
        ):
            os.mkdir("archive", 0o700, dir_fd=stage)
            with _fd(os.open("archive", _DIR, dir_fd=stage)) as archive:
                os.mkdir("blobs", 0o700, dir_fd=archive)
                with _fd(os.open("blobs", _DIR, dir_fd=archive)) as blobs:

                    def seal(kind: ArchiveBlobKind, raw: bytes) -> bytes:
                        encrypted = seal_archive_blob(
                            replace(prepared.scope, kind=kind), epoch_key, raw
                        )
                        identity = hashlib.sha256(encrypted).digest()
                        _write_file(blobs, identity.hex(), encrypted)
                        return identity

                    index = seal(
                        ArchiveBlobKind.INDEX, store.read_archive_image(request)
                    )
                    frames = store.read_archive_objects(request)
                    inventory: list[codec.Value] = [
                        [
                            identity.raw,
                            seal(ArchiveBlobKind.OBJECT, frames[identity]),
                        ]
                        for identity in sorted(frames, key=lambda item: item.raw)
                    ]
                    manifest = seal(
                        ArchiveBlobKind.MANIFEST,
                        codec.encode(
                            [
                                2,
                                prepared.history.metadata_digest.raw,
                                index,
                                [
                                    [
                                        row.capture.workspace.raw,
                                        row.capture.sequence,
                                        row.state.raw,
                                    ]
                                    for row in prepared.history.saves
                                ],
                                inventory,
                            ]
                        ),
                    )
                    os.fsync(blobs)
                completion = ArchiveCompletion(
                    prepared.scope, prepared.generation, CiphertextId(manifest)
                )
                signature = signer.sign_exact(completion.signing_bytes())
                _write_file(
                    archive,
                    "receipt.cbor",
                    _receipt(completion, signature, wrapped),
                )
                os.fsync(archive)
            try:
                linux._checked(
                    linux._LIBC.renameat2(
                        stage,
                        b"archive",
                        parent,
                        os.fsencode(destination.name),
                        _RENAME_NOREPLACE,
                    )
                )
            except FileExistsError:
                # Another publisher may have finished the exact same request.
                pass
            os.fsync(stage)
            os.fsync(parent)
