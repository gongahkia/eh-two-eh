"""Streaming retained contents and bounded logical trees, with injected byte IO only.

Resolvers must return at most codec.MAX_OBJECT bytes (or None); allocation inside
an arbitrary caller's resolver is outside this boundary. Sinks receive immutable
objects, not store transactions. A failed write may have emitted unrooted chunks.
"""

import hashlib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from enum import IntEnum
from itertools import batched, chain

from . import codec
from .codec import Value
from .errors import Code as C
from .errors import require
from .identities import ContentId, FullContentId, SnapshotId, StoredObjectId, TreeId

MASK = 2**64 - 1
state = 0x6A09E667F3BCC909
_table = []
for _ in range(256):
    state = (state * 6364136223846793005 + 1442695040888963407) & MASK
    _table.append(state)
TABLE = tuple(_table)
PREFETCH_WINDOW = 4


def chunk_bytes(feeds: Iterable[bytes]) -> Iterator[bytes]:
    minimum, maximum = 16384, 131072
    buffer = bytearray()
    scanned = rolling = 0
    for feed in feeds:
        if type(feed) is not bytes:
            raise TypeError("stream feeds must be bytes")
        offset = 0
        while offset < len(feed):
            count = min(maximum - len(buffer), len(feed) - offset)
            buffer.extend(feed[offset : offset + count])
            offset += count
            while len(buffer) >= minimum:
                if scanned == 0:
                    # At the first eligible cut the 64-byte hash window is
                    # wholly inside this chunk. Earlier bytes have rolled out.
                    for byte in buffer[minimum - 64 : minimum]:
                        rolling = ((rolling << 1) | (rolling >> 63)) & MASK
                        rolling ^= TABLE[byte]
                    scanned = minimum
                available = len(buffer)
                while scanned < available and rolling & 65535:
                    rolling = ((rolling << 1) | (rolling >> 63)) & MASK
                    rolling ^= TABLE[buffer[scanned]] ^ TABLE[buffer[scanned - 64]]
                    scanned += 1
                if scanned < maximum and rolling & 65535:
                    break
                yield bytes(buffer[:scanned])
                del buffer[:scanned]
                scanned = rolling = 0
    if buffer:
        yield bytes(buffer)


def write_content(
    feeds: Iterable[bytes],
    sink: Callable[[StoredObjectId, bytes], None],
    *,
    expected_size: int | None = None,
) -> ContentId:
    if expected_size is not None:
        require(
            type(expected_size) is int and 0 <= expected_size <= 2**62 - 1,
            C.INVALID_CONTENT,
            "invalid expected file size",
        )

    def put(kind: int, value: Value) -> StoredObjectId:
        raw = codec.pack(kind, codec.encode(value))
        identity = codec.object_id(raw)
        sink(identity, raw)
        return identity

    def checked_feeds() -> Iterator[bytes]:
        count = 0
        for feed in feeds:
            if type(feed) is not bytes:
                raise TypeError("stream feeds must be bytes")
            count += len(feed)
            require(count <= 2**62 - 1, C.RESOURCE_LIMIT, "file length bound")
            require(
                expected_size is None or count <= expected_size,
                C.INVALID_CONTENT,
                "file size exceeds declaration",
            )
            yield feed

    if expected_size is not None and expected_size <= 65536:
        # Inline encoding ignores chunk boundaries.
        data = bytearray()
        for feed in checked_feeds():
            data.extend(feed)
        require(len(data) == expected_size, C.INVALID_CONTENT, "file size mismatch")
        return ContentId(put(1, [1, bytes(data)]).raw)

    chunks = iter(chunk_bytes(checked_feeds()))
    prefix: list[bytes] = []
    prefix_size = 0
    for chunk in chunks:
        prefix.append(chunk)
        prefix_size += len(chunk)
        if prefix_size > 65536:
            break
    if prefix_size <= 65536:
        require(
            expected_size is None or expected_size == prefix_size,
            C.INVALID_CONTENT,
            "file size mismatch",
        )
        return ContentId(put(1, [1, b"".join(prefix)]).raw)
    refs: list[Value] = []
    total = 0
    digest = hashlib.sha256(b"yeokcham:content:v1\0")
    for chunk in chain(prefix, chunks):
        total += len(chunk)
        require(total <= 2**62 - 1, C.RESOURCE_LIMIT, "file length bound")
        require(len(refs) < 40000, C.RESOURCE_LIMIT, "manifest item bound")
        digest.update(chunk)
        refs.append([put(13, [1, chunk]).raw, len(chunk)])
    require(
        expected_size is None or total == expected_size,
        C.INVALID_CONTENT,
        "file size mismatch",
    )
    return ContentId(
        put(14, [1, total, 1, 64, 16384, 65536, 131072, digest.digest(), refs]).raw
    )


class Mode(IntEnum):
    REGULAR = 0
    EXECUTABLE = 1
    SYMLINK = 2


@dataclass(frozen=True)
class VerifiedContent:
    identity: ContentId
    full_id: FullContentId
    length: int
    data: bytes | None
    classification: str


@dataclass(frozen=True)
class Entry:
    kind: str
    mode: Mode | None = None
    data: bytes | None = None
    content: ContentId | None = None


@dataclass(frozen=True)
class Limits:
    objects: int = 65536
    depth: int = 256
    entries: int = 1048576
    path_bytes: int = 64 * 1024 * 1024

    def __post_init__(self) -> None:
        for value, ceiling in (
            (self.objects, 65536),
            (self.depth, 256),
            (self.entries, 1048576),
            (self.path_bytes, 64 * 1024 * 1024),
        ):
            if type(value) is not int or not 0 <= value <= ceiling:
                raise ValueError("limits may only reduce qualified bounds")


def array(value: Value, n: int) -> list[Value]:
    require(type(value) is list and len(value) == n, C.INVALID_CONTENT, "payload arity")
    assert isinstance(value, list)
    return value


def version(value: Value) -> None:
    require(type(value) is int, C.INVALID_CONTENT, "schema type")
    require(value == 1, C.UNSUPPORTED, "schema version")


def reference(value: Value) -> bytes:
    require(
        type(value) is bytes and len(value) == 32,
        C.INVALID_CONTENT,
        "reference must be 32 bytes",
    )
    assert isinstance(value, bytes)
    return value


class Verifier:
    """Each public call has fresh work counters; no root-only success is cached."""

    def __init__(
        self,
        resolver: Callable[[StoredObjectId], bytes | None],
        *,
        limits: Limits = Limits(),
        _canonical_manifests: set[ContentId] | None = None,
        _prefetch: Callable[[Iterable[StoredObjectId]], None] | None = None,
    ):
        self.resolver = resolver
        self.limits = limits
        self._canonical_manifests = _canonical_manifests
        self._prefetch = _prefetch

    def _read_ahead[T](
        self, items: Iterable[T], identity: Callable[[T], StoredObjectId]
    ) -> Iterator[T]:
        if self._prefetch is None:
            yield from items
            return
        for group in batched(items, PREFETCH_WINDOW):
            # the receiver uses its primary connection for the next read
            self._prefetch(map(identity, group[1:]))
            yield from group

    def _get(
        self, identity: StoredObjectId, seen: set[StoredObjectId]
    ) -> tuple[int, Value]:
        if identity not in seen:
            require(
                len(seen) < self.limits.objects,
                C.RESOURCE_LIMIT,
                "resolved object budget",
            )
            seen.add(identity)
        raw = self.resolver(identity)
        require(raw is not None, C.UNAVAILABLE, f"missing object {identity.hex()}")
        assert raw is not None
        env = codec.unpack(raw, identity)
        return env.kind, codec.decode(env.payload)

    def content(
        self, identity: ContentId, *, max_bytes: int = 65536
    ) -> VerifiedContent:
        return self._content(identity, max_bytes, False, set())

    def inspect_legacy(
        self, identity: ContentId, *, max_bytes: int = 65536
    ) -> VerifiedContent:
        return self._content(identity, max_bytes, True, set())

    def _content(
        self,
        identity: ContentId,
        bound: int,
        legacy: bool,
        seen: set[StoredObjectId],
        remaining: int | None = None,
    ) -> VerifiedContent:
        if type(identity) is not ContentId:
            raise TypeError("content requires ContentId")
        if type(bound) is not int or bound < 0:
            raise ValueError("display bound must be nonnegative")
        kind, value = self._get(StoredObjectId(identity.raw), seen)
        require(kind in (1, 14), C.INVALID_CONTENT, "wrong content object kind")
        digest = hashlib.sha256(b"yeokcham:content:v1\0")
        classification = "Canonical"
        if kind == 1:
            schema, data = array(value, 2)
            version(schema)
            require(type(data) is bytes, C.INVALID_CONTENT, "content is not bytes")
            assert isinstance(data, bytes)
            require(
                remaining is None or len(data) <= remaining,
                C.RESOURCE_LIMIT,
                "source byte budget",
            )
            if len(data) > 65536:
                require(legacy, C.NONCANONICAL, "oversized inline representation")
                classification = "LegacyReadableNoncanonical"
            digest.update(data)
            return VerifiedContent(
                identity,
                FullContentId(digest.digest()),
                len(data),
                data if len(data) <= bound else None,
                classification,
            )
        fields = array(value, 9)
        version(fields[0])
        total, algorithm, window, minimum, average, maximum, full, refs = fields[1:]
        require(
            all(
                type(x) is int
                for x in (total, algorithm, window, minimum, average, maximum)
            ),
            C.INVALID_CONTENT,
            "manifest scalar type",
        )
        require(
            (algorithm, window, minimum, average, maximum)
            == (1, 64, 16384, 65536, 131072),
            C.UNSUPPORTED,
            "chunk algorithm parameters",
        )
        require(
            type(total) is int
            and 0 < total <= 2**62 - 1
            and type(refs) is list
            and bool(refs),
            C.INVALID_CONTENT,
            "manifest length/references",
        )
        assert type(total) is int
        require(
            remaining is None or total <= remaining,
            C.RESOURCE_LIMIT,
            "source byte budget",
        )
        assert type(total) is int and isinstance(refs, list)
        require(total > 65536, C.NONCANONICAL, "short manifest")
        expected_full = reference(full)
        lengths = []
        identities = []
        for ref in refs:
            rid, n = array(ref, 2)
            identities.append(StoredObjectId(reference(rid)))
            require(
                type(n) is int and 0 < n <= 2**62 - 1, C.INVALID_CONTENT, "chunk length"
            )
            assert type(n) is int
            lengths.append(n)
        require(sum(lengths) == total, C.INVALID_CONTENT, "manifest length sum")
        output = bytearray()

        def feeds() -> Iterator[bytes]:
            for rid, n in self._read_ahead(
                zip(identities, lengths), lambda ref: ref[0]
            ):
                k, v = self._get(rid, seen)
                require(k == 13, C.INVALID_CONTENT, "manifest reference is not chunk")
                schema, data = array(v, 2)
                version(schema)
                require(type(data) is bytes, C.INVALID_CONTENT, "chunk is not bytes")
                assert isinstance(data, bytes)
                require(len(data) == n, C.INTEGRITY, "chunk length mismatch")
                digest.update(data)
                if total <= bound:
                    output.extend(data)
                yield data

        proofs = self._canonical_manifests
        if proofs is not None and identity in proofs:
            # The manifest fixes every chunk address and length. Recheck those
            # addresses and the full digest on this read, reusing only the
            # earlier rolling-hash proof of the boundaries.
            for _ in feeds():
                pass
        else:
            require(
                [len(chunk) for chunk in chunk_bytes(feeds())] == lengths,
                C.NONCANONICAL,
                "noncanonical chunk cuts",
            )
        require(digest.digest() == expected_full, C.INTEGRITY, "full content identity")
        if proofs is not None:
            proofs.add(identity)
        return VerifiedContent(
            identity,
            FullContentId(digest.digest()),
            total,
            bytes(output) if total <= bound else None,
            classification,
        )

    def tree(
        self, identity: TreeId, *, max_file_bytes: int = 65536
    ) -> dict[tuple[bytes, ...], Entry]:
        if type(identity) is not TreeId:
            raise TypeError("tree requires TreeId")
        return self._tree(identity, max_file_bytes, set())

    def snapshot(
        self,
        identity: SnapshotId,
        *,
        max_file_bytes: int = 65536,
        max_source_bytes: int | None = None,
    ) -> dict[tuple[bytes, ...], Entry]:
        return self._walk_snapshot(
            identity, max_file_bytes, max_source_bytes, collect=True
        )

    def verify_snapshot(
        self, identity: SnapshotId, *, max_source_bytes: int | None = None
    ) -> None:
        """Verify the complete closure and budgets without collecting path entries."""
        self._walk_snapshot(identity, 0, max_source_bytes, collect=False)

    def _walk_snapshot(
        self,
        identity: SnapshotId,
        max_file_bytes: int,
        max_source_bytes: int | None,
        *,
        collect: bool,
    ) -> dict[tuple[bytes, ...], Entry]:
        if max_source_bytes is not None and (
            type(max_source_bytes) is not int or max_source_bytes < 0
        ):
            raise ValueError("source byte budget must be nonnegative")
        seen: set[StoredObjectId] = set()
        return self._tree(
            self._snapshot_root(identity, seen),
            max_file_bytes,
            seen,
            max_source_bytes,
            collect=collect,
        )

    def snapshot_structure(
        self, identity: SnapshotId
    ) -> dict[tuple[bytes, ...], Entry]:
        """Verify tree metadata and return leaf references without reading leaf contents."""
        seen: set[StoredObjectId] = set()
        return self._tree(
            self._snapshot_root(identity, seen), 0, seen, metadata_only=True
        )

    def snapshot_path(
        self, identity: SnapshotId, path: tuple[bytes, ...]
    ) -> tuple[int | None, bytes] | None:
        """Check the addressed tree route and return the file or subtree fingerprint."""
        require(0 < len(path) <= self.limits.depth, C.RESOURCE_LIMIT, "tree path depth")
        seen: set[StoredObjectId] = set()
        tree = self._snapshot_root(identity, seen)
        entries = 0
        for depth, component in enumerate(path, 1):
            found = None
            for name, mode, target in self._children(tree, seen):
                entries += 1
                require(
                    entries <= self.limits.entries,
                    C.RESOURCE_LIMIT,
                    "path entry budget",
                )
                if name == component:
                    found = (mode, target)
            if found is None or depth == len(path):
                return found
            mode, target = found
            if mode is not None:
                return None
            tree = TreeId(target)
        return None

    def _snapshot_root(self, identity: SnapshotId, seen: set[StoredObjectId]) -> TreeId:
        if type(identity) is not SnapshotId:
            raise TypeError("snapshot requires SnapshotId")
        kind, value = self._get(StoredObjectId(identity.raw), seen)
        require(kind == 3, C.INVALID_CONTENT, "not a snapshot")
        schema, root = array(value, 2)
        version(schema)
        return TreeId(reference(root))

    def _children(
        self, identity: TreeId, seen: set[StoredObjectId]
    ) -> Iterator[tuple[bytes, int | None, bytes]]:
        kind, value = self._get(StoredObjectId(identity.raw), seen)
        require(kind == 2, C.INVALID_CONTENT, "child is not tree")
        schema, children = array(value, 2)
        version(schema)
        require(type(children) is list, C.INVALID_CONTENT, "tree entries type")
        assert isinstance(children, list)
        previous = b""
        for child in children:
            require(
                type(child) is list and len(child) in (3, 4),
                C.INVALID_CONTENT,
                "entry arity",
            )
            assert isinstance(child, list)
            tag, name = child[:2]
            require(
                type(tag) is int
                and tag in (0, 1)
                and len(child) == (4 if tag == 0 else 3),
                C.INVALID_CONTENT,
                "entry kind/arity",
            )
            require(
                type(name) is bytes
                and name not in (b"", b".", b"..")
                and b"/" not in name
                and b"\0" not in name,
                C.INVALID_CONTENT,
                "invalid raw name",
            )
            assert isinstance(name, bytes)
            require(name > previous, C.INVALID_CONTENT, "tree order/duplicate")
            previous = name
            target = reference(child[-1])
            if tag == 1:
                yield name, None, target
            else:
                mode = child[2]
                require(
                    type(mode) is int and mode in (0, 1, 2),
                    C.INVALID_CONTENT,
                    "file mode",
                )
                assert type(mode) is int
                yield name, mode, target

    def _tree(
        self,
        identity: TreeId,
        bound: int,
        seen: set[StoredObjectId],
        remaining: int | None = None,
        *,
        metadata_only: bool = False,
        collect: bool = True,
    ) -> dict[tuple[bytes, ...], Entry]:
        result = {}
        # Closure checks can reuse an exact content proof within this walk.
        # Charge source bytes for every occurrence, including shared contents.
        verified_contents: dict[ContentId, VerifiedContent] = {}
        entries = 0
        path_bytes = 0

        def walk(
            rid: TreeId, path: tuple[bytes, ...], ancestors: frozenset[TreeId]
        ) -> None:
            nonlocal entries, path_bytes, remaining
            require(
                len(path) <= self.limits.depth, C.RESOURCE_LIMIT, "tree depth budget"
            )
            require(rid not in ancestors, C.INVALID_CONTENT, "tree cycle")
            children = self._children(rid, seen)
            if self._prefetch is not None and not metadata_only:
                children = self._read_ahead(
                    children, lambda child: StoredObjectId(child[2])
                )
            for name, mode, target in children:
                new_path = path + (name,)
                entries += 1
                path_bytes += sum(map(len, new_path))
                require(
                    entries <= self.limits.entries
                    and path_bytes <= self.limits.path_bytes,
                    C.RESOURCE_LIMIT,
                    "expanded tree budget",
                )
                if mode is None:
                    if collect:
                        result[new_path] = Entry("directory")
                    walk(TreeId(target), new_path, ancestors | {rid})
                else:
                    content_id = ContentId(target)
                    data = None
                    if not metadata_only:
                        verified = verified_contents.get(content_id)
                        if verified is None:
                            verified = self._content(
                                content_id, bound, False, seen, remaining
                            )
                            if bound == 0:
                                verified_contents[content_id] = verified
                        data = verified.data
                        if remaining is not None:
                            require(
                                verified.length <= remaining,
                                C.RESOURCE_LIMIT,
                                "source byte budget",
                            )
                            remaining -= verified.length
                    if collect:
                        result[new_path] = Entry("file", Mode(mode), data, content_id)

        walk(identity, (), frozenset())
        return result


@dataclass(frozen=True)
class File:
    name: bytes
    mode: Mode
    content: ContentId


@dataclass(frozen=True)
class Directory:
    name: bytes
    tree: TreeId


def encode_tree(entries: Iterable[File | Directory]) -> bytes:
    rows: list[Value] = []
    names: set[bytes] = set()
    for entry in entries:
        require(len(rows) < 40000, C.RESOURCE_LIMIT, "tree item budget")
        if type(entry) not in (File, Directory):
            raise TypeError("tree entry requires File or Directory")
        name = entry.name
        require(
            type(name) is bytes
            and name not in (b"", b".", b"..")
            and b"/" not in name
            and b"\0" not in name,
            C.INVALID_CONTENT,
            "invalid raw name",
        )
        require(name not in names, C.INVALID_CONTENT, "duplicate name")
        names.add(name)
        if isinstance(entry, File):
            if type(entry.mode) is not Mode or type(entry.content) is not ContentId:
                raise TypeError("file requires Mode and ContentId")
            rows.append([0, name, int(entry.mode), entry.content.raw])
        else:
            if type(entry.tree) is not TreeId:
                raise TypeError("directory requires TreeId")
            rows.append([1, name, entry.tree.raw])
    rows.sort(
        key=lambda row: (
            row[1] if isinstance(row, list) and isinstance(row[1], bytes) else b""
        )
    )
    return codec.pack(2, codec.encode([1, rows]))


def encode_snapshot(root: TreeId) -> bytes:
    if type(root) is not TreeId:
        raise TypeError("snapshot requires TreeId")
    return codec.pack(3, codec.encode([1, root.raw]))
