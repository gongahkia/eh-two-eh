"""Publish and read addressable history objects over a file tree or HTTPS."""

import os
import stat
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from io import BytesIO
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO

from . import _observation_linux as linux
from . import codec, content
from .attachment_writer import _RENAME_NOREPLACE
from .errors import Code, ContentError, require
from .identities import RecordId, StoredObjectId
from .observation import _fd
from .reference_history import (
    MAX_INCREMENTAL_CONTROLS,
    MAX_INCREMENTAL_METADATA,
    AddressedHistoryHeader,
    GovernanceEvidence,
    HistoryCheckpoint,
    HistoryControl,
    HistoryHeader,
    Resolver,
)
from .reference_https import HTTPSArtifacts
from .reference_workflow_store import ReferenceWorkflowStore
from .signing_provider import ExternalEd25519Signer

_VERSION = b"yeokcham/reference/incremental-history/v1"
_GOVERNED_VERSION = b"yeokcham/reference/governed-history/v1"
_ADDRESSED_VERSION = b"yeokcham/reference/addressed-history/v2"
_ADDRESSED_GOVERNED = b"yeokcham/reference/addressed-governed-history/v2"
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _write_header(header: HistoryHeader, *, addressed: bool) -> bytes:
    records: list[codec.Value] = [
        [row.identity.raw, int(row.accepted), row.wire]
        for row in (() if addressed else header.controls)
    ]
    governed = header.governance is not None
    if addressed:
        layout = _ADDRESSED_GOVERNED if governed else _ADDRESSED_VERSION
    else:
        layout = _GOVERNED_VERSION if governed else _VERSION
    fields: list[codec.Value] = [
        layout,
        header.checkpoint.signing_bytes(),
        header.signature,
        list(header.authority),
        records,
    ]
    if header.governance is not None:
        fields.extend(
            (
                [[wire, sig] for wire, sig in header.governance.policies],
                [[record.raw, proof] for record, proof in header.governance.receipts],
            )
        )
    raw = codec.encode(fields)
    require(
        len(raw) <= MAX_INCREMENTAL_METADATA,
        Code.RESOURCE_LIMIT,
        "incremental history header budget",
    )
    return raw


def _read_header(
    stream: BinaryIO, fetch_control: Callable[[RecordId], bytes]
) -> HistoryHeader:
    value = codec.decode(
        stream.read(MAX_INCREMENTAL_METADATA + 1),
        max_bytes=MAX_INCREMENTAL_METADATA,
        max_items=7 * MAX_INCREMENTAL_CONTROLS + 530,
        max_depth=4,
    )
    if (
        type(value) is not list
        or not value
        or value[0]
        not in (_VERSION, _GOVERNED_VERSION, _ADDRESSED_VERSION, _ADDRESSED_GOVERNED)
    ):
        raise ContentError(Code.UNSUPPORTED, "incremental history framing")
    addressed = value[0] in (_ADDRESSED_VERSION, _ADDRESSED_GOVERNED)
    governed = value[0] in (_GOVERNED_VERSION, _ADDRESSED_GOVERNED)
    fields = content.array(value, 7 if governed else 5)
    _, wire, signature, authority, controls = fields[:5]
    if (
        type(wire) is not bytes
        or type(signature) is not bytes
        or len(signature) != 64
        or type(authority) is not list
        or len(authority) > 128
        or type(controls) is not list
        or len(controls) > MAX_INCREMENTAL_CONTROLS
        or (addressed and controls)
    ):
        raise ContentError(Code.INVALID_ENCODING, "incremental history fields")
    epochs = tuple(item for item in authority if type(item) is bytes)
    require(
        len(authority) == len(epochs)
        and epochs == tuple(sorted(set(epochs)))
        and all(1 <= len(row) <= 16384 for row in epochs),
        Code.NONCANONICAL,
        "incremental authority order or bounds",
    )
    parsed = []
    for row in controls:
        record, role, payload = content.array(row, 3)
        if type(role) is not int or role not in (0, 1) or type(payload) is not bytes:
            raise ContentError(
                Code.INVALID_ENCODING, "incremental history record fields"
            )
        parsed.append(
            HistoryControl(RecordId(content.reference(record)), role == 1, payload)
        )
    evidence = _read_governance(fields[5], fields[6]) if governed else None
    checkpoint = HistoryCheckpoint.decode(wire)
    if addressed:
        return AddressedHistoryHeader(
            checkpoint,
            signature,
            epochs,
            (),
            governance=evidence,
            fetch_control=fetch_control,
        )
    return HistoryHeader(
        checkpoint,
        signature,
        epochs,
        tuple(parsed),
        governance=evidence,
    )


def _read_governance(
    policies: codec.Value, receipts: codec.Value
) -> GovernanceEvidence:
    if (
        type(policies) is not list
        or not 1 <= len(policies) <= 128
        or type(receipts) is not list
        or len(receipts) > MAX_INCREMENTAL_CONTROLS
    ):
        raise ContentError(Code.RESOURCE_LIMIT, "governed history evidence bounds")
    chain = []
    cuts = []
    for item in policies:
        wire, signature = content.array(item, 2)
        if (
            type(wire) is not bytes
            or not 1 <= len(wire) <= 65536
            or type(signature) is not bytes
            or len(signature) != 64
        ):
            raise ContentError(Code.INVALID_ENCODING, "governed policy fields")
        chain.append((wire, signature))
    for item in receipts:
        record, proof = content.array(item, 2)
        if type(proof) is not bytes or not 1 <= len(proof) <= 4 * 1024 * 1024:
            raise ContentError(Code.INVALID_ENCODING, "governed receipt fields")
        cuts.append((RecordId(content.reference(record)), proof))
    return GovernanceEvidence(tuple(chain), tuple(cuts))


@contextmanager
def _file(parent: int, name: str, maximum: int) -> Iterator[BinaryIO]:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    with os.fdopen(os.open(name, flags, dir_fd=parent), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode),
            Code.INVALID_CONTENT,
            "incremental artifact entry must be regular",
        )
        require(
            1 <= info.st_size <= maximum,
            Code.RESOURCE_LIMIT,
            "incremental artifact entry size",
        )
        yield stream


def _write_file(parent: int, name: str, raw: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=parent), "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


@contextmanager
def open_incremental(
    source: str, *, ca_file: Path | None = None
) -> Iterator[tuple[HistoryHeader, Resolver]]:
    if source.startswith("https://"):
        with closing(HTTPSArtifacts(source.rstrip("/"), ca_file=ca_file)) as artifacts:

            def fetch_control(identity: RecordId) -> bytes:
                return artifacts.fetch(
                    lambda stream: stream.read(),
                    suffix="/controls/" + identity.hex(),
                    max_bytes=MAX_INCREMENTAL_METADATA,
                )

            header = artifacts.fetch(
                lambda stream: _read_header(stream, fetch_control),
                suffix="/history",
                max_bytes=MAX_INCREMENTAL_METADATA,
            )

            def fetch(identity: StoredObjectId) -> bytes:
                return artifacts.fetch(
                    lambda stream: stream.read(),
                    suffix="/objects/" + identity.hex(),
                    max_bytes=codec.MAX_OBJECT,
                )

            yield header, fetch
        return

    with _fd(os.open(source, _DIR)) as root:

        def read_control(identity: RecordId) -> bytes:
            with (
                _fd(os.open("controls", _DIR, dir_fd=root)) as controls,
                _file(controls, identity.hex(), MAX_INCREMENTAL_METADATA) as stream,
            ):
                raw = stream.read(MAX_INCREMENTAL_METADATA + 1)
                require(
                    len(raw) <= MAX_INCREMENTAL_METADATA,
                    Code.RESOURCE_LIMIT,
                    "incremental control length",
                )
                return raw

        with _file(root, "history", MAX_INCREMENTAL_METADATA) as stream:
            header = _read_header(stream, read_control)
        with _fd(os.open("objects", _DIR, dir_fd=root)) as objects:

            def read(identity: StoredObjectId) -> bytes:
                with _file(objects, identity.hex(), codec.MAX_OBJECT) as stream:
                    raw = stream.read(codec.MAX_OBJECT + 1)
                    require(
                        len(raw) <= codec.MAX_OBJECT,
                        Code.RESOURCE_LIMIT,
                        "incremental object length",
                    )
                    return raw

            yield header, read


def write_incremental(
    path: Path,
    store: ReferenceWorkflowStore,
    record: RecordId,
    signer: ExternalEd25519Signer,
) -> HistoryCheckpoint:
    """Publish one complete immutable directory, with exact replay of an existing offer."""
    if not path.name or path.name in (".", ".."):
        raise ValueError("incremental offer needs a directory name")
    with _fd(os.open(path.parent, _DIR)) as parent:
        try:
            existing = os.open(path.name, _DIR, dir_fd=parent)
        except FileNotFoundError:
            existing = None
        if existing is not None:
            with (
                _fd(existing) as root,
                _fd(os.open("objects", _DIR, dir_fd=root)) as objects,
            ):
                with _file(root, "history", MAX_INCREMENTAL_METADATA) as stream:
                    raw = stream.read(MAX_INCREMENTAL_METADATA + 1)

                def unused(_: RecordId) -> bytes:
                    raise AssertionError("offer framing cannot fetch controls")

                decoded = _read_header(BytesIO(raw), unused)
                addressed = isinstance(decoded, AddressedHistoryHeader)
                expected = {"history", "objects"}
                if addressed:
                    expected.add("controls")
                with os.scandir(root) as entries:
                    require(
                        {entry.name for entry in islice(entries, len(expected) + 1)}
                        == expected,
                        Code.INTEGRITY,
                        "existing incremental offer contains unexpected entries",
                    )
                count = 0

                def check(identity: StoredObjectId, raw: bytes) -> None:
                    nonlocal count
                    with _file(objects, identity.hex(), codec.MAX_OBJECT) as stream:
                        require(
                            stream.read(len(raw) + 1) == raw,
                            Code.INTEGRITY,
                            "existing incremental offer differs",
                        )
                    count += 1

                header = store.offer_incremental(record, signer, check)
                with os.scandir(objects) as entries:
                    require(
                        sum(1 for _ in islice(entries, count + 1)) == count,
                        Code.INTEGRITY,
                        "existing incremental offer contains unexpected objects",
                    )
                require(
                    _write_header(header, addressed=addressed) == raw,
                    Code.INTEGRITY,
                    "existing incremental checkpoint differs",
                )
                if addressed:
                    with _fd(os.open("controls", _DIR, dir_fd=root)) as controls:
                        _check_controls(controls, header)
                os.fsync(parent)
            return header.checkpoint

        # create and resolve temporary files through the originally opened parent
        with TemporaryDirectory(
            prefix=".yeokcham-transfer-", dir=f"/proc/self/fd/{parent}"
        ) as scratch:
            name = Path(scratch).name
            with _fd(os.open(name, _DIR, dir_fd=parent)) as root:
                os.mkdir("bundle", 0o700, dir_fd=root)
                with _fd(os.open("bundle", _DIR, dir_fd=root)) as bundle:
                    os.mkdir("objects", 0o700, dir_fd=bundle)
                    with _fd(os.open("objects", _DIR, dir_fd=bundle)) as objects:

                        def retain(identity: StoredObjectId, raw: bytes) -> None:
                            _write_file(objects, identity.hex(), raw)

                        header = store.offer_incremental(record, signer, retain)
                        os.fsync(objects)
                    os.mkdir("controls", 0o700, dir_fd=bundle)
                    with _fd(os.open("controls", _DIR, dir_fd=bundle)) as controls:
                        for row in header.controls:
                            _write_file(controls, row.identity.hex(), row.wire)
                        os.fsync(controls)
                    _write_file(
                        bundle, "history", _write_header(header, addressed=True)
                    )
                    os.fsync(bundle)
                linux._checked(
                    linux._LIBC.renameat2(
                        root,
                        b"bundle",
                        parent,
                        os.fsencode(path.name),
                        _RENAME_NOREPLACE,
                    )
                )
                os.fsync(root)
                os.fsync(parent)
        return header.checkpoint


def _check_controls(controls: int, header: HistoryHeader) -> None:
    with os.scandir(controls) as entries:
        require(
            sum(1 for _ in islice(entries, len(header.controls) + 1))
            == len(header.controls),
            Code.INTEGRITY,
            "existing incremental offer contains unexpected controls",
        )
    for row in header.controls:
        with _file(controls, row.identity.hex(), MAX_INCREMENTAL_METADATA) as stream:
            require(
                stream.read(len(row.wire) + 1) == row.wire,
                Code.INTEGRITY,
                "existing incremental control differs",
            )
