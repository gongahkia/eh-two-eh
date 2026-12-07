"""Verify an authenticated archive inventory against exact local history."""

import hashlib
import sqlite3
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace

from . import archive_limits, codec, content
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

_MAX_SAVES = archive_limits.LEGACY_SAVES
_MAX_OBJECTS = archive_limits.LEGACY_OBJECTS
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


@dataclass(frozen=True)
class ArchiveCatalog:
    version: int
    history: ArchiveHistory
    metadata: tuple[CiphertextId, ...]
    metadata_size: int | None
    objects: dict[StoredObjectId, CiphertextId]


@dataclass(frozen=True)
class ArchiveFootprint:
    objects: int
    unique_bytes: int


def _identity(value: codec.Value) -> bytes:
    if type(value) is not bytes or len(value) != 32:
        raise ContentError(Code.INVALID_CONTENT, "invalid archive identity")
    return value


def _history(
    data: codec.Value, digest: MetadataDigest, *, limit: int = _MAX_SAVES
) -> ArchiveHistory:
    if type(data) is not list or len(data) > limit:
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


def _objects(
    data: codec.Value, *, limit: int = _MAX_OBJECTS
) -> dict[StoredObjectId, CiphertextId]:
    if type(data) is not list or len(data) > limit:
        raise ContentError(Code.RESOURCE_LIMIT, "archive object inventory limit")
    result = {}
    before = b""
    for row in data:
        if type(row) is not list or len(row) != 2:
            raise ContentError(Code.INVALID_CONTENT, "invalid archive object inventory")
        raw, ciphertext = map(_identity, content.array(row, 2))
        require(raw > before, Code.INVALID_CONTENT, "archive object inventory order")
        before = raw
        result[StoredObjectId(raw)] = CiphertextId(ciphertext)
    return result


def verify_archived_saves(db: sqlite3.Connection, history: ArchiveHistory) -> None:
    rows = db.execute(
        "SELECT space,seq,snapshot FROM save ORDER BY space,seq LIMIT ?",
        (len(history.saves) + 1,),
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


def walk_segmented_objects(
    roots: tuple[SnapshotId | ContentId, ...],
    fetch: Callable[[StoredObjectId], bytes | None],
    visit: Callable[[StoredObjectId, bytes], None],
) -> tuple[ArchiveFootprint, set[StoredObjectId]]:
    """Verify retained roots, visiting each immutable frame once with bounded memory."""
    seen: set[StoredObjectId] = set()
    cache: OrderedDict[StoredObjectId, bytes] = OrderedDict()
    cache_bytes = reads = read_bytes = unique_bytes = 0

    def resolve(identity: StoredObjectId) -> bytes | None:
        nonlocal cache_bytes, reads, read_bytes, unique_bytes
        reads += 1
        require(
            reads <= archive_limits.CLOSURE_READS,
            Code.RESOURCE_LIMIT,
            "archive closure read limit",
        )
        data = cache.get(identity)
        if data is None:
            data = fetch(identity)
            if data is None:
                return None
            cache[identity] = data
            cache_bytes += len(data)
            while cache_bytes > 16 * 1024 * 1024:
                cache_bytes -= len(cache.popitem(last=False)[1])
        else:
            cache.move_to_end(identity)
        read_bytes += len(data)
        require(
            read_bytes <= archive_limits.CLOSURE_BYTES,
            Code.RESOURCE_LIMIT,
            "archive closure byte limit",
        )
        if identity not in seen:
            unique_bytes += len(data)
            require(
                unique_bytes <= archive_limits.OBJECT_BYTES
                and len(seen) < archive_limits.OBJECTS,
                Code.RESOURCE_LIMIT,
                "segmented archive object inventory budget",
            )
            # Check the address before making any frame reusable on interruption.
            codec.unpack(data, identity)
            visit(identity, data)
            seen.add(identity)
        return data

    verifier = content.Verifier(resolve)
    for root in roots:
        if isinstance(root, SnapshotId):
            verifier.verify_snapshot(root)
        else:
            verifier.content(root, max_bytes=0)
    return ArchiveFootprint(len(seen), unique_bytes), seen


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
    read: Callable[[CiphertextId], bytes | None],
) -> ArchiveCatalog:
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
    if version == 3:
        size, segments = content.array(metadata_ref, 2)
        require(
            type(size) is int and 0 < size <= archive_limits.IMAGE_BYTES,
            Code.RESOURCE_LIMIT,
            "archive metadata size",
        )
        assert isinstance(size, int)
        require(
            isinstance(segments, list)
            and len(segments)
            == (size + archive_limits.SEGMENT_BYTES - 1)
            // archive_limits.SEGMENT_BYTES,
            Code.INVALID_CONTENT,
            "archive metadata segment count differs",
        )
        assert isinstance(segments, list)
        return ArchiveCatalog(
            version,
            _history(
                _read_pages(scope, key, saves, archive_limits.SAVES, read),
                MetadataDigest(_identity(digest)),
                limit=archive_limits.SAVES,
            ),
            tuple(CiphertextId(_identity(ref)) for ref in segments),
            size,
            _objects(
                _read_pages(scope, key, objects, archive_limits.OBJECTS, read),
                limit=archive_limits.OBJECTS,
            ),
        )

    require(version in (1, 2), Code.UNSUPPORTED, "private history manifest version")
    history = _history(saves, MetadataDigest(_identity(digest)))
    return ArchiveCatalog(
        version,
        history,
        (CiphertextId(_identity(metadata_ref)),),
        None,
        _objects(objects),
    )


def _read_pages(
    scope: ArchiveScope,
    key: bytes,
    refs: codec.Value,
    limit: int,
    read: Callable[[CiphertextId], bytes | None],
) -> list[codec.Value]:
    require(
        isinstance(refs, list)
        and len(refs)
        <= (limit + archive_limits.PAGE_ROWS - 1) // archive_limits.PAGE_ROWS,
        Code.RESOURCE_LIMIT,
        "archive catalog page limit",
    )
    assert isinstance(refs, list)
    rows: list[codec.Value] = []
    for offset, ref in enumerate(refs):
        page = codec.decode(
            _open_ciphertext(
                scope, key, ArchiveBlobKind.INDEX, CiphertextId(_identity(ref)), read
            ),
            max_items=1 + 4 * archive_limits.PAGE_ROWS,
            max_depth=3,
        )
        minimum = 1 if offset == len(refs) - 1 else archive_limits.PAGE_ROWS
        require(
            isinstance(page, list) and minimum <= len(page) <= archive_limits.PAGE_ROWS,
            Code.NONCANONICAL,
            "archive catalog page size",
        )
        assert isinstance(page, list)
        rows.extend(page)
    return rows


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
    catalog: ArchiveCatalog,
    read: Callable[[CiphertextId], bytes | None],
) -> bytes:
    pieces: list[bytes] = []
    for offset, identity in enumerate(catalog.metadata):
        piece = _open_ciphertext(scope, key, ArchiveBlobKind.INDEX, identity, read)
        if catalog.metadata_size is not None:
            size = min(
                archive_limits.SEGMENT_BYTES,
                catalog.metadata_size - offset * archive_limits.SEGMENT_BYTES,
            )
            require(
                len(piece) == size,
                Code.INTEGRITY,
                "archive metadata segment size differs",
            )
        pieces.append(piece)
    metadata = b"".join(pieces)
    require(
        hashlib.sha256(metadata).digest() == catalog.history.metadata_digest.raw,
        Code.INTEGRITY,
        "archive metadata differs from completed backup",
    )
    return metadata


class SegmentedObjects(Mapping[StoredObjectId, bytes]):
    def __init__(
        self,
        refs: dict[StoredObjectId, CiphertextId],
        fetch: Callable[[StoredObjectId], bytes | None],
    ):
        self.refs = refs
        self.fetch = fetch

    def __getitem__(self, identity: StoredObjectId) -> bytes:
        if identity not in self.refs:
            raise KeyError(identity)
        data = self.fetch(identity)
        if data is None:
            raise ContentError(
                Code.UNAVAILABLE, f"missing archived object {identity.hex()}"
            )
        return data

    def __len__(self) -> int:
        return len(self.refs)

    def __iter__(self) -> Iterator[StoredObjectId]:
        return iter(self.refs)


def archived_object_reader(
    scope: ArchiveScope,
    key: bytes,
    catalog: ArchiveCatalog,
    read: Callable[[CiphertextId], bytes | None],
) -> SegmentedObjects:
    def fetch(identity: StoredObjectId) -> bytes | None:
        ref = catalog.objects.get(identity)
        return (
            None
            if ref is None
            else _open_ciphertext(scope, key, ArchiveBlobKind.OBJECT, ref, read)
        )

    return SegmentedObjects(catalog.objects, fetch)


def _verified_objects(
    *,
    scope: ArchiveScope,
    key: bytes,
    expected: ArchiveHistory,
    acknowledged_manifest: CiphertextId,
    encrypted_manifest: bytes,
    read: Callable[[CiphertextId], bytes | None],
) -> tuple[VerifiedHistoryCoverage, Mapping[StoredObjectId, bytes], bytes]:
    if (
        type(scope) is not ArchiveScope
        or scope.kind is not ArchiveBlobKind.MANIFEST
        or type(expected) is not ArchiveHistory
        or type(acknowledged_manifest) is not CiphertextId
        or type(encrypted_manifest) is not bytes
    ):
        raise TypeError("exact archive history and acknowledged manifest required")
    catalog = _read_manifest(
        scope, key, acknowledged_manifest, encrypted_manifest, read
    )
    history, inventory = catalog.history, catalog.objects
    require(
        history == expected, Code.INTEGRITY, "archive history differs from exact backup"
    )

    metadata = read_archive_metadata(scope, key, catalog, read)

    roots: tuple[SnapshotId | ContentId, ...] = (
        tuple(dict.fromkeys(save.state for save in history.saves))
        if catalog.version == 1
        else _managed_roots(metadata, scope.repository, history)
    )
    reader = archived_object_reader(scope, key, catalog, read)
    verified: Mapping[StoredObjectId, bytes]
    if catalog.version == 3:
        _, seen = walk_segmented_objects(roots, reader.get, lambda *_: None)
        verified = reader
    else:
        verified = _collect_objects(roots, reader.get)
        seen = set(verified)
    require(
        seen == inventory.keys(),
        Code.INVALID_CONTENT,
        "archive inventory contains unrelated objects",
    )
    return (
        VerifiedHistoryCoverage(acknowledged_manifest, history, len(verified)),
        verified,
        metadata,
    )
