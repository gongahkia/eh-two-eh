"""Bounded file and HTTPS framing for accepted history packs."""

from pathlib import Path
from typing import BinaryIO

from . import codec, content
from .errors import Code, ContentError, require
from .identities import RecordId
from .reference_history import (
    HISTORY_CAPABILITIES,
    MAX_CONTROLS,
    HistoryCheckpoint,
    HistoryControl,
    HistoryOffer,
)
from .reference_offer_io import (
    _HEADER_LIMIT,
    _exact,
    _length,
    _packet,
    _read_artifact,
    _write_artifact,
)

_MAGIC = b"YEOKCHAM-REFERENCE-ACCEPTED-HISTORY\n\x01"


def read_history_stream(stream: BinaryIO) -> HistoryOffer:
    require(
        _exact(stream, len(_MAGIC)) == _MAGIC,
        Code.UNSUPPORTED,
        "accepted history framing",
    )
    caps, wire, signature, authority, controls, state, count = content.array(
        codec.decode(
            _exact(stream, _length(stream, _HEADER_LIMIT)),
            max_bytes=_HEADER_LIMIT,
            max_items=4 * MAX_CONTROLS + 144,
            max_depth=4,
        ),
        7,
    )
    require(
        caps == HISTORY_CAPABILITIES,
        Code.UNSUPPORTED,
        "accepted history capabilities differ",
    )
    if (
        type(wire) is not bytes
        or type(signature) is not bytes
        or len(signature) != 64
        or type(authority) is not list
        or len(authority) > 128
        or type(controls) is not list
        or len(controls) > MAX_CONTROLS
    ):
        raise ContentError(Code.INVALID_ENCODING, "accepted history header")
    epochs = tuple(item for item in authority if type(item) is bytes)
    require(
        len(epochs) == len(authority)
        and epochs == tuple(sorted(set(epochs)))
        and all(1 <= len(item) <= 16384 for item in epochs),
        Code.NONCANONICAL,
        "accepted history authority order or bounds",
    )
    parsed = []
    before = b""
    for row in controls:
        record, kind, payload = content.array(row, 3)
        raw_id = content.reference(record)
        if type(kind) is not int or kind not in (0, 1) or type(payload) is not bytes:
            raise ContentError(Code.INVALID_ENCODING, "accepted history record fields")
        require(before < raw_id, Code.NONCANONICAL, "history control order")
        parsed.append(HistoryControl(RecordId(raw_id), kind == 1, payload))
        before = raw_id
    return HistoryOffer(
        HistoryCheckpoint.decode(wire),
        signature,
        epochs,
        tuple(parsed),
        _packet(stream, state, count),
    )


def read_history(path: Path, *, parent: int | None = None) -> HistoryOffer:
    return _read_artifact(path, read_history_stream, parent=parent)


def write_history(path: Path, offer: HistoryOffer) -> None:
    _write_artifact(
        path,
        magic=_MAGIC,
        fields=[
            HISTORY_CAPABILITIES,
            offer.checkpoint.signing_bytes(),
            offer.signature,
            list(offer.authority),
            [[row.identity.raw, int(row.accepted), row.wire] for row in offer.controls],
        ],
        packet=offer.packet,
        same=lambda parent: read_history(Path(path.name), parent=parent) == offer,
    )
