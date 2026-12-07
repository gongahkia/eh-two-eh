"""Frame exact public State packets for file and network transfer."""

import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from . import codec, content
from .errors import Code, ContentError, require
from .identities import SnapshotId, StoredObjectId
from .reference_bootstrap import ReferenceBootstrap
from .reference_workflow_store import _CAPABILITIES, ReferenceOffer
from .snapshot_packet import _MAX_BYTES, _MAX_OBJECTS, SnapshotPacket

_OFFER_MAGIC = b"YEOKCHAM-REFERENCE-OFFER\n\x01"
_COMPACT_OFFER_MAGIC = b"YEOKCHAM-REFERENCE-OFFER\n\x02"
_BOOTSTRAP_MAGIC = b"YEOKCHAM-REFERENCE-BOOTSTRAP\n\x01"
_HEADER_LIMIT = 2 * 1024 * 1024 + 1024
MAX_TRANSFER = _MAX_BYTES + _HEADER_LIMIT + _MAX_OBJECTS * 36 + 64


def _exact(stream: BinaryIO, count: int) -> bytes:
    raw = stream.read(count)
    require(len(raw) == count, Code.INVALID_ENCODING, "truncated reference offer")
    return raw


def _length(stream: BinaryIO, maximum: int) -> int:
    size = int.from_bytes(_exact(stream, 4), "big")
    require(1 <= size <= maximum, Code.RESOURCE_LIMIT, "reference offer frame length")
    return size


def _packet(stream: BinaryIO, state: codec.Value, count: codec.Value) -> SnapshotPacket:
    require(
        type(count) is int and 1 <= count <= _MAX_OBJECTS,
        Code.INVALID_ENCODING,
        "reference offer object count",
    )
    assert type(count) is int
    snapshot = SnapshotId(content.reference(state))
    objects = []
    previous = b""
    total = 0
    for _ in range(count):
        identity = _exact(stream, 32)
        require(previous < identity, Code.NONCANONICAL, "reference offer object order")
        size = _length(stream, codec.MAX_OBJECT)
        total += size
        require(
            total <= _MAX_BYTES, Code.RESOURCE_LIMIT, "reference offer object bytes"
        )
        objects.append((StoredObjectId(identity), _exact(stream, size)))
        previous = identity
    require(not stream.read(1), Code.INVALID_ENCODING, "trailing reference offer bytes")
    return SnapshotPacket(snapshot, tuple(objects))


def read_offer_stream(stream: BinaryIO) -> ReferenceOffer:
    magic = _exact(stream, len(_OFFER_MAGIC))
    require(
        magic in (_OFFER_MAGIC, _COMPACT_OFFER_MAGIC),
        Code.UNSUPPORTED,
        "reference offer framing",
    )
    caps, candidate, state, count = content.array(
        codec.decode(
            _exact(stream, _length(stream, _HEADER_LIMIT)),
            max_bytes=_HEADER_LIMIT,
            max_items=5,
            max_depth=2,
        ),
        4,
    )
    require(
        caps == _CAPABILITIES, Code.UNSUPPORTED, "reference capability profile differs"
    )
    require(type(candidate) is bytes, Code.INVALID_ENCODING, "reference offer header")
    assert isinstance(candidate, bytes)
    return ReferenceOffer(
        _CAPABILITIES,
        candidate,
        _packet(stream, state, count),
        compact=magic == _COMPACT_OFFER_MAGIC,
    )


def read_bootstrap_stream(stream: BinaryIO) -> ReferenceBootstrap:
    require(
        _exact(stream, len(_BOOTSTRAP_MAGIC)) == _BOOTSTRAP_MAGIC,
        Code.UNSUPPORTED,
        "reference bootstrap framing",
    )
    caps, intent, signature, authority, state, count = content.array(
        codec.decode(
            _exact(stream, _length(stream, _HEADER_LIMIT)),
            max_bytes=_HEADER_LIMIT,
            max_items=135,
            max_depth=3,
        ),
        6,
    )
    require(
        caps == _CAPABILITIES, Code.UNSUPPORTED, "reference capability profile differs"
    )
    if (
        type(intent) is not bytes
        or len(intent) > 512
        or type(signature) is not bytes
        or len(signature) != 64
        or type(authority) is not list
    ):
        raise ContentError(Code.INVALID_ENCODING, "reference bootstrap header")
    records = tuple(item for item in authority if type(item) is bytes)
    require(
        len(records) == len(authority)
        and 1 <= len(records) <= 128
        and all(1 <= len(item) <= 16384 for item in records)
        and tuple(sorted(set(records))) == records,
        Code.NONCANONICAL,
        "bootstrap authority order or bounds",
    )
    return ReferenceBootstrap(intent, signature, records, _packet(stream, state, count))


def _read_artifact[T](
    path: Path, decode: Callable[[BinaryIO], T], *, parent: int | None = None
) -> T:
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent), "rb"
    ) as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode),
            Code.INVALID_CONTENT,
            "reference artifact must be a regular file",
        )
        require(
            info.st_size <= MAX_TRANSFER,
            Code.RESOURCE_LIMIT,
            "reference artifact file size",
        )
        return decode(stream)


def read_offer(path: Path, *, parent: int | None = None) -> ReferenceOffer:
    return _read_artifact(path, read_offer_stream, parent=parent)


def read_bootstrap(path: Path, *, parent: int | None = None) -> ReferenceBootstrap:
    return _read_artifact(path, read_bootstrap_stream, parent=parent)


def _write_packet(
    stream: BinaryIO, magic: bytes, fields: list[codec.Value], packet: SnapshotPacket
) -> None:
    header = codec.encode([*fields, packet.state.raw, len(packet.objects)])
    require(
        len(header) <= _HEADER_LIMIT and 1 <= len(packet.objects) <= _MAX_OBJECTS,
        Code.RESOURCE_LIMIT,
        "reference offer header bound",
    )
    stream.write(magic)
    stream.write(len(header).to_bytes(4, "big"))
    stream.write(header)
    total = 0
    previous = b""
    for identity, raw in packet.objects:
        total += len(raw)
        require(
            previous < identity.raw
            and 1 <= len(raw) <= codec.MAX_OBJECT
            and total <= _MAX_BYTES,
            Code.INVALID_CONTENT,
            "bounded sorted reference offer objects required",
        )
        stream.write(identity.raw)
        stream.write(len(raw).to_bytes(4, "big"))
        stream.write(raw)
        previous = identity.raw


def _write_artifact(
    path: Path,
    *,
    magic: bytes,
    fields: list[codec.Value],
    packet: SnapshotPacket,
    same: Callable[[int], bool],
) -> None:
    write_checked_file(
        path, lambda stream: _write_packet(stream, magic, fields, packet), same
    )


def write_checked_file(
    path: Path, write: Callable[[BinaryIO], None], same: Callable[[int], bool]
) -> None:
    """Publish complete bytes without replacing a previous or concurrent result."""
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temp = ".yeokcham-offer-" + os.urandom(16).hex()
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                write(stream)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(
                    temp,
                    path.name,
                    src_dir_fd=parent,
                    dst_dir_fd=parent,
                    follow_symlinks=False,
                )
            except FileExistsError:
                require(same(parent), Code.INTEGRITY, "existing output differs")
        finally:
            os.unlink(temp, dir_fd=parent)
        os.fsync(parent)
    finally:
        os.close(parent)


def write_offer(path: Path, offer: ReferenceOffer) -> None:
    require(
        offer.capabilities == _CAPABILITIES,
        Code.UNSUPPORTED,
        "reference capability profile differs",
    )
    _write_artifact(
        path,
        magic=_COMPACT_OFFER_MAGIC if offer.compact else _OFFER_MAGIC,
        fields=[offer.capabilities, offer.candidate],
        packet=offer.packet,
        same=lambda parent: read_offer(Path(path.name), parent=parent) == offer,
    )


def write_bootstrap(path: Path, bootstrap: ReferenceBootstrap) -> None:
    _write_artifact(
        path,
        magic=_BOOTSTRAP_MAGIC,
        fields=[
            _CAPABILITIES,
            bootstrap.intent,
            bootstrap.signature,
            list(bootstrap.authority),
        ],
        packet=bootstrap.packet,
        same=lambda parent: read_bootstrap(Path(path.name), parent=parent) == bootstrap,
    )
