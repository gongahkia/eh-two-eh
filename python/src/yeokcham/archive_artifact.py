"""A durable file carrier for encrypted archive manifests and receipts."""

import fcntl
import hashlib
import hmac
import os
import shutil
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from . import _observation_linux as linux
from . import archive_limits, archive_range, codec
from .archive_coverage import (
    ArchiveBase,
    CiphertextId,
    _identity,
    _managed_roots,
    walk_segmented_objects,
)
from .archive_crypto import (
    AccountId,
    ArchiveBlobKind,
    ArchiveEpochId,
    ArchiveScope,
    open_archive_blob,
    seal_archive_blob,
)
from .archive_receipt import ArchiveCompletion
from .archive_recovery_key import recover_epoch_key, wrap_epoch_key
from .archive_workflow_store import ArchiveWorkflowStore, PreparedArchive
from .attachment_writer import _RENAME_NOREPLACE
from .errors import Code, require
from .identities import RepositoryId, StoredObjectId
from .object_files import StoreError, checked_path, private_stat
from .observation import _fd
from .reference_incremental_io import _DIR, _file, _write_file
from .signing_provider import ExternalEd25519Signer

_BLOB_LIMIT = 8 * 1024 * 1024 + 512
_STAGING_BATCH = 128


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
    progress: Callable[[str], None] | None = None,
    base: ArchiveBase | None = None,
) -> None:
    """Write a segmented immutable archive from its pinned Store image."""

    def manifest(seal: Callable[[ArchiveBlobKind, bytes], bytes]) -> bytes:
        image = store.read_archive_image(request)
        index: list[codec.Value] = [
            seal(
                ArchiveBlobKind.INDEX,
                image[offset : offset + archive_limits.SEGMENT_BYTES],
            )
            for offset in range(0, len(image), archive_limits.SEGMENT_BYTES)
        ]
        metadata = store._metadata
        inventory: dict[bytes, bytes] = {}
        reused = 0

        def retain(identity: StoredObjectId, raw: bytes) -> None:
            nonlocal reused
            inherited = None if base is None else base.catalog.objects.get(identity)
            if inherited is None:
                inventory[identity.raw] = seal(ArchiveBlobKind.OBJECT, raw)
            else:
                inventory[identity.raw] = inherited.raw
                reused += 1

        ranged = archive_range.is_range(image)
        require(
            not ranged or base is None,
            Code.INVALID_CONTENT,
            "a Save range has no backup base",
        )
        with metadata._reader():
            walk_segmented_objects(
                _managed_roots(
                    image, prepared.scope.repository, prepared.history, ranged=ranged
                ),
                metadata._files.read,
                retain,
            )

        def pages(rows: Sequence[codec.Value]) -> list[codec.Value]:
            return [
                seal(
                    ArchiveBlobKind.INDEX,
                    codec.encode(
                        list(rows[offset : offset + archive_limits.PAGE_ROWS])
                    ),
                )
                for offset in range(0, len(rows), archive_limits.PAGE_ROWS)
            ]

        result: list[codec.Value] = [
            archive_range.CATALOG_VERSION if ranged else (3 if base is None else 4),
            prepared.history.metadata_digest.raw,
            [len(image), index],
            pages(
                [
                    [row.capture.workspace.raw, row.capture.sequence, row.state.raw]
                    for row in prepared.history.saves
                ]
            ),
            pages([[identity, inventory[identity]] for identity in sorted(inventory)]),
        ]
        if base is not None:
            result.append(base.manifest.raw)
            if progress is not None:
                progress(f"Reused {reused} objects from the verified backup base.")
        return codec.encode(result)

    _write_resumable(
        destination,
        prepared,
        recovery_key,
        signer,
        manifest,
        progress,
        None if base is None else base.manifest,
    )


def _mkdir(directory: int, name: str) -> None:
    with suppress(FileExistsError):
        os.mkdir(name, 0o700, dir_fd=directory)
        os.fsync(directory)


def _write_stage_file(
    directory: int, name: str, data: bytes, *, sync_directory: bool = True
) -> None:
    # The stage lease excludes another writer. A cut can leave this temporary name.
    scratch = ".writing"
    with suppress(FileNotFoundError):
        os.unlink(scratch, dir_fd=directory)
    _write_file(directory, scratch, data)
    os.rename(scratch, name, src_dir_fd=directory, dst_dir_fd=directory)
    if sync_directory:
        os.fsync(directory)


def _write_resumable(
    destination: Path,
    prepared: PreparedArchive,
    recovery_key: bytes,
    signer: ExternalEd25519Signer,
    manifest: Callable[[Callable[[ArchiveBlobKind, bytes], bytes]], bytes],
    progress: Callable[[str], None] | None,
    base: CiphertextId | None,
) -> None:
    destination = checked_path(destination)
    scope = prepared.scope
    leaf = os.fsencode(destination.name)
    fields: list[codec.Value] = [
        3,
        leaf,
        scope.repository.raw,
        scope.account.raw,
        scope.epoch.raw,
        prepared.generation,
        prepared.history.metadata_digest.raw,
        signer.public_key,
    ]
    if base is not None:
        fields.append(base.raw)
    pin = hashlib.sha256(codec.encode(fields)).hexdigest()
    stage_name = ".yeokcham-backup-" + pin
    with _fd(os.open(destination.parent, _DIR)) as parent:
        try:
            os.stat(leaf, follow_symlinks=False, dir_fd=parent)
        except FileNotFoundError:
            pass
        else:
            os.fsync(parent)
            return
        _mkdir(parent, stage_name)
        with _fd(os.open(stage_name, _DIR, dir_fd=parent)) as stage:
            private_stat(stage, directory=True)
            try:
                fcntl.flock(stage, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise StoreError(
                    "Busy", "this encrypted backup is already running"
                ) from error
            recovery_scope = replace(scope, kind=ArchiveBlobKind.RECOVERY_KEY)
            try:
                wrapped = _bytes(stage, "epoch", 512)
            except FileNotFoundError:
                epoch = os.urandom(32)
                wrapped = wrap_epoch_key(recovery_scope, recovery_key, epoch)
                try:
                    _write_stage_file(stage, "epoch", wrapped)
                except OSError:
                    # No content can have been staged before the wrapped key.
                    with suppress(OSError):
                        shutil.rmtree(stage_name, dir_fd=parent)
                        os.fsync(parent)
                    raise
            else:
                epoch = recover_epoch_key(recovery_scope, recovery_key, wrapped)
            _mkdir(stage, "memo")
            _mkdir(stage, "archive")
            with (
                _fd(os.open("memo", _DIR, dir_fd=stage)) as memo,
                _fd(os.open("archive", _DIR, dir_fd=stage)) as archive,
            ):
                private_stat(memo, directory=True)
                private_stat(archive, directory=True)
                _mkdir(archive, "blobs")
                with _fd(os.open("blobs", _DIR, dir_fd=archive)) as blobs:
                    private_stat(blobs, directory=True)
                    written = reused = 0
                    pending_links: dict[str, str] = {}

                    def link_blobs() -> None:
                        if not pending_links:
                            return
                        # Persist all memo names before linking their ciphertext
                        # into the archive. A retry can rebuild an unlinked batch.
                        os.fsync(memo)
                        for identity, name in pending_links.items():
                            try:
                                os.link(
                                    name,
                                    identity,
                                    src_dir_fd=memo,
                                    dst_dir_fd=blobs,
                                    follow_symlinks=False,
                                )
                            except FileExistsError:
                                require(
                                    _bytes(blobs, identity, _BLOB_LIMIT)
                                    == _bytes(memo, name, _BLOB_LIMIT),
                                    Code.INTEGRITY,
                                    "staged archive link differs",
                                )
                        pending_links.clear()

                    def seal(kind: ArchiveBlobKind, raw: bytes) -> bytes:
                        nonlocal written, reused
                        aad = replace(scope, kind=kind)
                        # The lookup identity reveals no plaintext address without the epoch key.
                        name = hmac.digest(
                            epoch,
                            b"yeokcham/backup-stage/v1\0"
                            + bytes((kind,))
                            + hashlib.sha256(raw).digest(),
                            "sha256",
                        ).hex()
                        try:
                            encrypted = _bytes(memo, name, _BLOB_LIMIT)
                        except FileNotFoundError:
                            encrypted = seal_archive_blob(aad, epoch, raw)
                            _write_stage_file(
                                memo, name, encrypted, sync_directory=False
                            )
                            written += 1
                        else:
                            require(
                                open_archive_blob(aad, epoch, encrypted) == raw,
                                Code.INTEGRITY,
                                "staged archive blob differs",
                            )
                            reused += 1
                        identity = hashlib.sha256(encrypted).digest()
                        pending_links[identity.hex()] = name
                        if len(pending_links) >= _STAGING_BATCH:
                            link_blobs()
                        if (
                            progress is not None
                            and (written + reused) % archive_limits.PAGE_ROWS == 0
                        ):
                            link_blobs()
                            progress(
                                f"Staged {written + reused} encrypted blobs ({reused} reused)."
                            )
                        return identity

                    catalog = seal(ArchiveBlobKind.MANIFEST, manifest(seal))
                    link_blobs()
                    # The memo is sufficient to rebuild staged links until
                    # the receipt is written and the archive is published.
                    os.fsync(blobs)
                    if progress is not None:
                        progress(
                            f"Staged {written + reused} encrypted blobs ({reused} reused)."
                        )
                completion = ArchiveCompletion(
                    scope, prepared.generation, CiphertextId(catalog)
                )
                receipt = _receipt(
                    completion, signer.sign_exact(completion.signing_bytes()), wrapped
                )
                _write_stage_file(archive, "receipt.cbor", receipt)
            require(
                os.path.samestat(
                    os.fstat(stage),
                    os.stat(stage_name, dir_fd=parent, follow_symlinks=False),
                ),
                Code.INTEGRITY,
                "archive staging directory was replaced",
            )
            with suppress(FileExistsError):
                linux._checked(
                    linux._LIBC.renameat2(
                        stage, b"archive", parent, leaf, _RENAME_NOREPLACE
                    )
                )
            os.fsync(stage)
            os.fsync(parent)
            # The published directory holds its own links to every verified blob.
            with suppress(OSError):
                shutil.rmtree(stage_name, dir_fd=parent)
                os.fsync(parent)


def write_archive_artifact(
    destination: Path,
    scope: ArchiveScope,
    generation: int,
    recovery_key: bytes,
    signer: ExternalEd25519Signer,
    manifest: Callable[[Callable[[ArchiveBlobKind, bytes], bytes]], bytes],
) -> None:
    """Publish one encrypted carrier; callers verify the final destination."""
    destination = checked_path(destination)
    if not destination.name:
        raise ValueError("archive requires a directory name")
    with _fd(os.open(destination.parent, _DIR)) as parent:
        try:
            os.stat(destination.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            os.fsync(parent)
            return
        epoch_key = os.urandom(32)
        recovery_scope = replace(scope, kind=ArchiveBlobKind.RECOVERY_KEY)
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
                            replace(scope, kind=kind), epoch_key, raw
                        )
                        identity = hashlib.sha256(encrypted).digest()
                        _write_file(blobs, identity.hex(), encrypted)
                        return identity

                    encrypted_manifest = seal(ArchiveBlobKind.MANIFEST, manifest(seal))
                    os.fsync(blobs)
                completion = ArchiveCompletion(
                    scope, generation, CiphertextId(encrypted_manifest)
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
