"""Read and write bounded offline offers for the local reference workflow."""

import os
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO

from . import codec, content
from .errors import Code, require
from .identities import SnapshotId, StoredObjectId
from .reference_workflow_store import _CAPABILITIES, ReferenceOffer
from .snapshot_packet import _MAX_BYTES, _MAX_OBJECTS, SnapshotPacket

_MAGIC = b"YEOKCHAM-REFERENCE-OFFER\n\x01"
_HEADER_LIMIT = 2 * 1024 * 1024 + 1024


def _exact(stream: BinaryIO, count: int) -> bytes:
    raw = stream.read(count)
    require(len(raw) == count, Code.INVALID_ENCODING, "truncated reference offer")
    return raw


def _length(stream: BinaryIO, maximum: int) -> int:
    size = int.from_bytes(_exact(stream, 4), "big")
    require(1 <= size <= maximum, Code.RESOURCE_LIMIT, "reference offer frame length")
    return size


def read_offer(path: Path) -> ReferenceOffer:
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode),
            Code.INVALID_CONTENT,
            "reference offer requires a regular file",
        )
        require(
            info.st_size <= _MAX_BYTES + _HEADER_LIMIT + _MAX_OBJECTS * 36 + 64,
            Code.RESOURCE_LIMIT,
            "reference offer file size",
        )
        require(
            _exact(stream, len(_MAGIC)) == _MAGIC,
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
            caps == _CAPABILITIES,
            Code.UNSUPPORTED,
            "reference capability profile differs",
        )
        require(
            type(candidate) is bytes
            and type(count) is int
            and 1 <= count <= _MAX_OBJECTS,
            Code.INVALID_ENCODING,
            "reference offer header",
        )
        assert isinstance(candidate, bytes) and type(count) is int
        snapshot = SnapshotId(content.reference(state))
        objects = []
        previous = b""
        total = 0
        for _ in range(count):
            identity = _exact(stream, 32)
            require(
                previous < identity, Code.NONCANONICAL, "reference offer object order"
            )
            size = _length(stream, codec.MAX_OBJECT)
            total += size
            require(
                total <= _MAX_BYTES, Code.RESOURCE_LIMIT, "reference offer object bytes"
            )
            objects.append((StoredObjectId(identity), _exact(stream, size)))
            previous = identity
        require(
            not stream.read(1), Code.INVALID_ENCODING, "trailing reference offer bytes"
        )
        return ReferenceOffer(
            _CAPABILITIES, candidate, SnapshotPacket(snapshot, tuple(objects))
        )


def write_offer(path: Path, offer: ReferenceOffer) -> None:
    require(
        offer.capabilities == _CAPABILITIES,
        Code.UNSUPPORTED,
        "reference capability profile differs",
    )
    packet = offer.packet
    header = codec.encode(
        [offer.capabilities, offer.candidate, packet.state.raw, len(packet.objects)]
    )
    require(
        len(header) <= _HEADER_LIMIT and 1 <= len(packet.objects) <= _MAX_OBJECTS,
        Code.RESOURCE_LIMIT,
        "reference offer header bound",
    )
    with NamedTemporaryFile(dir=path.parent) as stream:
        stream.write(_MAGIC)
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
        stream.flush()
        os.fsync(stream.fileno())
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                os.link(
                    Path(stream.name).name,
                    path.name,
                    src_dir_fd=parent,
                    dst_dir_fd=parent,
                    follow_symlinks=False,
                )
            except FileExistsError:
                require(
                    read_offer(path) == offer, Code.INTEGRITY, "existing offer differs"
                )
            os.fsync(parent)
        finally:
            os.close(parent)
