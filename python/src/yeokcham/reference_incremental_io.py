"""Publish and read addressable history objects over a file tree or HTTPS."""

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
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
    GovernanceEvidence,
    HistoryCheckpoint,
    HistoryControl,
    HistoryHeader,
    Resolver,
)
from .reference_https import fetch_artifact
from .reference_workflow_store import ReferenceWorkflowStore
from .signing_provider import ExternalEd25519Signer

_VERSION = b"yeokcham/reference/incremental-history/v1"
_GOVERNED_VERSION = b"yeokcham/reference/governed-history/v1"
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _write_header(header: HistoryHeader) -> bytes:
    records: list[codec.Value] = [
        [row.identity.raw, int(row.accepted), row.wire] for row in header.controls
    ]
    fields: list[codec.Value] = [
        _VERSION if header.governance is None else _GOVERNED_VERSION,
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


def _read_header(stream: BinaryIO) -> HistoryHeader:
    value = codec.decode(
        stream.read(MAX_INCREMENTAL_METADATA + 1),
        max_bytes=MAX_INCREMENTAL_METADATA,
        max_items=7 * MAX_INCREMENTAL_CONTROLS + 530,
        max_depth=4,
    )
    if (
        type(value) is not list
        or not value
        or value[0] not in (_VERSION, _GOVERNED_VERSION)
    ):
        raise ContentError(Code.UNSUPPORTED, "incremental history framing")
    governed = value[0] == _GOVERNED_VERSION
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
    return HistoryHeader(
        HistoryCheckpoint.decode(wire),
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
        prefix = source.rstrip("/")
        header = fetch_artifact(
            prefix + "/history",
            _read_header,
            ca_file=ca_file,
            max_bytes=MAX_INCREMENTAL_METADATA,
        )

        def fetch(identity: StoredObjectId) -> bytes:
            return fetch_artifact(
                prefix + "/objects/" + identity.hex(),
                lambda stream: stream.read(),
                ca_file=ca_file,
                max_bytes=codec.MAX_OBJECT,
            )

        yield header, fetch
        return

    with _fd(os.open(source, _DIR)) as root:
        with _file(root, "history", MAX_INCREMENTAL_METADATA) as stream:
            header = _read_header(stream)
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
) -> None:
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
                with os.scandir(root) as entries:
                    require(
                        {entry.name for entry in islice(entries, 3)}
                        == {"history", "objects"},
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
                with _file(root, "history", MAX_INCREMENTAL_METADATA) as stream:
                    require(
                        header == _read_header(stream),
                        Code.INTEGRITY,
                        "existing incremental checkpoint differs",
                    )
                os.fsync(parent)
            return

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
                    _write_file(bundle, "history", _write_header(header))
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
