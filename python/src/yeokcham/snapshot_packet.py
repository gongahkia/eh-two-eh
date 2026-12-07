"""Verify the exact object closure of a separately authorized public State."""

from collections.abc import Callable
from dataclasses import dataclass

from . import content
from .errors import Code, require
from .identities import SnapshotId, StoredObjectId

_MAX_OBJECTS = 32_768
_MAX_BYTES = 128 * 1024 * 1024


@dataclass(frozen=True)
class SnapshotPacket:
    state: SnapshotId
    objects: tuple[tuple[StoredObjectId, bytes], ...]


def freeze_snapshot(
    state: SnapshotId, read: Callable[[StoredObjectId], bytes | None]
) -> SnapshotPacket:
    """Reduce a verified public resolver to the exact reachable packet."""
    selected: dict[StoredObjectId, bytes] = {}
    size = 0

    def get(identity: StoredObjectId) -> bytes | None:
        nonlocal size
        if identity in selected:
            return selected[identity]
        require(
            len(selected) < _MAX_OBJECTS, Code.RESOURCE_LIMIT, "packet object limit"
        )
        raw = read(identity)
        if raw is not None:
            require(type(raw) is bytes, Code.INVALID_CONTENT, "packet object bytes")
            size += len(raw)
            require(size <= _MAX_BYTES, Code.RESOURCE_LIMIT, "packet byte limit")
            selected[identity] = raw
        return raw

    content.Verifier(get).snapshot(state, max_file_bytes=0)
    return SnapshotPacket(
        state, tuple(sorted(selected.items(), key=lambda pair: pair[0].raw))
    )


def verify_snapshot_packet(
    expected: SnapshotId,
    packet: SnapshotPacket,
) -> SnapshotPacket:
    """Verify exact admitted State scope before returning any staged result."""
    available = _packet_objects(expected, packet)
    reduced = freeze_snapshot(expected, available.get)
    require(
        len(reduced.objects) == len(available),
        Code.INVALID_CONTENT,
        "packet has objects outside the authorized closure",
    )
    return reduced


def read_snapshot_basis(
    state: SnapshotId, read: Callable[[StoredObjectId], bytes | None]
) -> tuple[dict[tuple[bytes, ...], content.Entry], set[StoredObjectId]]:
    """Verify the basis and collect only its reachable object addresses."""
    identities: set[StoredObjectId] = set()

    def get(identity: StoredObjectId) -> bytes | None:
        identities.add(identity)
        return read(identity)

    tree = content.Verifier(get).snapshot(state, max_file_bytes=0)
    return tree, identities


def verify_compact_snapshot_packet(
    expected: SnapshotId,
    packet: SnapshotPacket,
    basis: set[StoredObjectId],
    read: Callable[[StoredObjectId], bytes | None],
) -> SnapshotPacket:
    """Rebuild an exact result using a previously verified basis closure."""
    available = _packet_objects(expected, packet)
    require(
        available.keys().isdisjoint(basis),
        Code.NONCANONICAL,
        "compact packet repeats a basis object",
    )

    def get(identity: StoredObjectId) -> bytes | None:
        return read(identity) if identity in basis else available.get(identity)

    reduced = freeze_snapshot(expected, get)
    require(
        available.keys() <= {identity for identity, _ in reduced.objects},
        Code.INVALID_CONTENT,
        "packet has objects outside the authorized closure",
    )
    return reduced


def _packet_objects(
    expected: SnapshotId, packet: SnapshotPacket
) -> dict[StoredObjectId, bytes]:
    if type(expected) is not SnapshotId or type(packet) is not SnapshotPacket:
        raise TypeError("expected an exact State and snapshot packet")
    require(
        expected == packet.state,
        Code.INTEGRITY,
        "public State does not match exact selection",
    )
    require(
        type(packet.objects) is tuple and 1 <= len(packet.objects) <= _MAX_OBJECTS,
        Code.RESOURCE_LIMIT,
        "packet object limit",
    )
    available = {}
    before = b""
    size = 0
    for identity, raw in packet.objects:
        require(
            type(identity) is StoredObjectId
            and identity.raw > before
            and type(raw) is bytes,
            Code.INVALID_CONTENT,
            "packet has duplicate, unordered or malformed objects",
        )
        before = identity.raw
        size += len(raw)
        require(size <= _MAX_BYTES, Code.RESOURCE_LIMIT, "packet byte limit")
        available[identity] = raw
    return available
