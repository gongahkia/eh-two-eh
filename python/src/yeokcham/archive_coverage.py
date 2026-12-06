"""Verify an authenticated archive inventory against exact local history."""

import hashlib
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace

from . import codec, content
from .archive_crypto import ArchiveBlobKind, ArchiveScope, open_archive_blob
from .archive_image import archive_image
from .errors import Code, ContentError, require
from .identities import (
    CaptureId,
    ContentId,
    Identity,
    RepositoryId,
    SnapshotId,
    StoredObjectId,
    WorkspaceId,
)
from .retained_roots import retained_roots

_MAX_SAVES = 4096
_MAX_OBJECTS = 32768
_MAX_READ_BYTES = 512 * 1024 * 1024
_MAX_READS = 1_000_000


class CiphertextId(Identity):
    pass


class MetadataDigest(Identity):
    pass


@dataclass(frozen=True)
class ArchivedSave:
    capture: CaptureId
    state: SnapshotId


@dataclass(frozen=True)
class ArchiveHistory:
    metadata_digest: MetadataDigest
    saves: tuple[ArchivedSave, ...]


@dataclass(frozen=True)
class VerifiedHistoryCoverage:
    manifest: CiphertextId
    history: ArchiveHistory
    objects: int


def _identity(value: codec.Value) -> bytes:
    if type(value) is not bytes or len(value) != 32:
        raise ContentError(Code.INVALID_CONTENT, "invalid archive identity")
    return value


def _history(data: codec.Value, digest: MetadataDigest) -> ArchiveHistory:
    if type(data) is not list or len(data) > _MAX_SAVES:
        raise ContentError(Code.RESOURCE_LIMIT, "archive Save inventory limit")
    saves = []
    last = (b"", -1)
    for row in data:
        if type(row) is not list or len(row) != 3:
            raise ContentError(Code.INVALID_CONTENT, "invalid archived Save entry")
        space, seq, snapshot = row
        if (
            type(space) is not bytes
            or len(space) != 16
            or type(seq) is not int
            or not 0 <= seq < 2**63
            or (space, seq) <= last
        ):
            raise ContentError(
                Code.INVALID_CONTENT, "archive Save inventory order or identity"
            )
        last = space, seq
        saves.append(
            ArchivedSave(
                CaptureId(WorkspaceId(space), seq), SnapshotId(_identity(snapshot))
            )
        )
    return ArchiveHistory(digest, tuple(saves))


def _objects(data: codec.Value) -> dict[StoredObjectId, CiphertextId]:
    if type(data) is not list or len(data) > _MAX_OBJECTS:
        raise ContentError(Code.RESOURCE_LIMIT, "archive object inventory limit")
    result = {}
    before = b""
    for row in data:
        if type(row) is not list or len(row) != 2:
            raise ContentError(Code.INVALID_CONTENT, "invalid archive object inventory")
        raw, ciphertext = map(_identity, row)
        require(raw > before, Code.INVALID_CONTENT, "archive object inventory order")
        before = raw
        result[StoredObjectId(raw)] = CiphertextId(ciphertext)
    return result


def verify_archived_saves(db: sqlite3.Connection, history: ArchiveHistory) -> None:
    rows = db.execute(
        "SELECT space,seq,snapshot FROM save ORDER BY space,seq LIMIT ?",
        (_MAX_SAVES + 1,),
    ).fetchall()
    require(
        rows
        == [
            (s.capture.workspace.raw, s.capture.sequence, s.state.raw)
            for s in history.saves
        ],
        Code.INTEGRITY,
        "managed archive Saves differ from the completed image",
    )


def _managed_roots(
    image: bytes, repository: RepositoryId, history: ArchiveHistory
) -> tuple[SnapshotId | ContentId, ...]:
    with archive_image(image, repository) as (db, profile):
        verify_archived_saves(db, history)
        return retained_roots(db, profile)


def _collect_objects(
    roots: tuple[SnapshotId | ContentId, ...],
    fetch: Callable[[StoredObjectId], bytes | None],
) -> dict[StoredObjectId, bytes]:
    verified: dict[StoredObjectId, bytes] = {}
    reads = bytes_read = unique_bytes = 0

    def resolve(identity: StoredObjectId) -> bytes | None:
        nonlocal reads, bytes_read, unique_bytes
        reads += 1
        require(reads <= _MAX_READS, Code.RESOURCE_LIMIT, "archive closure read limit")
        data = verified.get(identity)
        if data is None:
            data = fetch(identity)
            if data is None:
                return None
            unique_bytes += len(data)
            require(
                unique_bytes <= 128 * 1024 * 1024 and len(verified) < _MAX_OBJECTS,
                Code.RESOURCE_LIMIT,
                "archive object inventory budget",
            )
            verified[identity] = data
        bytes_read += len(data)
        require(
            bytes_read <= _MAX_READ_BYTES,
            Code.RESOURCE_LIMIT,
            "archive closure byte limit",
        )
        return data

    verifier = content.Verifier(resolve)
    for root in roots:
        if isinstance(root, SnapshotId):
            verifier.snapshot(root, max_file_bytes=0)
        else:
            verifier.content(root, max_bytes=0)
    return verified


def verify_history_coverage(
    *,
    scope: ArchiveScope,
    key: bytes,
    expected: ArchiveHistory,
    acknowledged_manifest: CiphertextId,
    encrypted_manifest: bytes,
    read: Callable[[CiphertextId], bytes | None],
) -> VerifiedHistoryCoverage:
    """Check exact metadata and all retained Save objects before reporting coverage."""
    coverage, _, _ = _verified_objects(
        scope=scope,
        key=key,
        expected=expected,
        acknowledged_manifest=acknowledged_manifest,
        encrypted_manifest=encrypted_manifest,
        read=read,
    )
    return coverage


def _read_manifest(
    scope: ArchiveScope,
    key: bytes,
    identity: CiphertextId,
    encrypted: bytes,
) -> tuple[int, ArchiveHistory, CiphertextId, dict[StoredObjectId, CiphertextId]]:
    require(
        len(encrypted) <= 8 * 1024 * 1024 + 512,
        Code.RESOURCE_LIMIT,
        "archive manifest byte limit",
    )
    require(
        hashlib.sha256(encrypted).digest() == identity.raw,
        Code.INTEGRITY,
        "archive manifest differs from acknowledged identity",
    )
    manifest = codec.decode(
        open_archive_blob(scope, key, encrypted),
        max_depth=4,
        max_items=3 * _MAX_OBJECTS + 4 * _MAX_SAVES + 8,
    )
    if type(manifest) is not list or len(manifest) != 5 or type(manifest[0]) is not int:
        raise ContentError(Code.INVALID_ENCODING, "invalid private history manifest")
    version, digest, metadata_ref, saves, objects = manifest
    assert type(version) is int
    require(version in (1, 2), Code.UNSUPPORTED, "private history manifest version")
    history = _history(saves, MetadataDigest(_identity(digest)))
    return version, history, CiphertextId(_identity(metadata_ref)), _objects(objects)


def _open_ciphertext(
    scope: ArchiveScope,
    key: bytes,
    kind: ArchiveBlobKind,
    identity: CiphertextId,
    read: Callable[[CiphertextId], bytes | None],
) -> bytes:
    envelope = read(identity)
    if envelope is None:
        raise ContentError(
            Code.UNAVAILABLE, f"missing exact archive ciphertext ({kind.name.lower()})"
        )
    require(type(envelope) is bytes, Code.INVALID_CONTENT, "invalid archive ciphertext")
    require(
        len(envelope) <= 8 * 1024 * 1024 + 512,
        Code.RESOURCE_LIMIT,
        "archive ciphertext byte limit",
    )
    require(
        hashlib.sha256(envelope).digest() == identity.raw,
        Code.INTEGRITY,
        "archive ciphertext identity differs",
    )
    return open_archive_blob(replace(scope, kind=kind), key, envelope)


def read_archive_metadata(
    scope: ArchiveScope,
    key: bytes,
    identity: CiphertextId,
    history: ArchiveHistory,
    read: Callable[[CiphertextId], bytes | None],
) -> bytes:
    metadata = _open_ciphertext(scope, key, ArchiveBlobKind.INDEX, identity, read)
    require(
        hashlib.sha256(metadata).digest() == history.metadata_digest.raw,
        Code.INTEGRITY,
        "archive metadata differs from completed backup",
    )
    return metadata


def _verified_objects(
    *,
    scope: ArchiveScope,
    key: bytes,
    expected: ArchiveHistory,
    acknowledged_manifest: CiphertextId,
    encrypted_manifest: bytes,
    read: Callable[[CiphertextId], bytes | None],
) -> tuple[VerifiedHistoryCoverage, dict[StoredObjectId, bytes], bytes]:
    if (
        type(scope) is not ArchiveScope
        or scope.kind is not ArchiveBlobKind.MANIFEST
        or type(expected) is not ArchiveHistory
        or type(acknowledged_manifest) is not CiphertextId
        or type(encrypted_manifest) is not bytes
    ):
        raise TypeError("exact archive history and acknowledged manifest required")
    version, history, metadata_ref, inventory = _read_manifest(
        scope, key, acknowledged_manifest, encrypted_manifest
    )
    require(
        history == expected, Code.INTEGRITY, "archive history differs from exact backup"
    )

    metadata = read_archive_metadata(scope, key, metadata_ref, history, read)

    def fetch(identity: StoredObjectId) -> bytes | None:
        ref = inventory.get(identity)
        return (
            None
            if ref is None
            else _open_ciphertext(scope, key, ArchiveBlobKind.OBJECT, ref, read)
        )

    roots: tuple[SnapshotId | ContentId, ...] = (
        tuple(dict.fromkeys(save.state for save in history.saves))
        if version == 1
        else _managed_roots(metadata, scope.repository, history)
    )
    verified = _collect_objects(roots, fetch)
    require(
        verified.keys() == inventory.keys(),
        Code.INVALID_CONTENT,
        "archive inventory contains unrelated objects",
    )
    return (
        VerifiedHistoryCoverage(acknowledged_manifest, history, len(verified)),
        verified,
        metadata,
    )
