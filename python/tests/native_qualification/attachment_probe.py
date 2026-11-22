"""Disposable absent-root and marker admission witnesses. No product installer."""

import errno
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

from fresh_v2_probe import Refusal, flush_dir, rejected
from native_probe import DIR, Native, guard_root, opened, refused
from operation_vectors import REPO, SPACE, wire
from ownership_control_probe import MARKER_DOMAIN, binding, marker
from yeokcham import codec, content
from yeokcham.codec import Value
from yeokcham.identities import TreeId

TOKEN = bytes.fromhex("00112233445566778899aabbccddeeff")
INTENT_DOMAIN = b"yeokcham/space-attachment-intent/v1\0"
META = ".yeokcham-v2"
LOCATOR = "attachment.cbor"
LEAF = "managed"
STAGE = "stage"
BOOT = UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()).bytes
EMPTY_TREE = codec.object_id(content.encode_tree([]))
EMPTY = codec.object_id(content.encode_snapshot(TreeId(EMPTY_TREE.raw))).raw


def key(handle_probe: Path, fd: int, boot: bytes) -> list[Value]:
    info = os.fstat(fd)
    report = subprocess.check_output(
        [handle_probe, f"/proc/self/fd/{fd}/.", "."],
        pass_fds=(fd,),
        text=True,
    ).split()
    mount = int(report[1]).to_bytes(8, "big")
    assert int(report[2]) == info.st_ino
    return [
        0,
        boot,
        mount,
        os.major(info.st_dev),
        os.minor(info.st_dev),
        2,
        77,
        bytes.fromhex(report[4]),
    ]


@contextmanager
def bound(
    name: Path, native: Native, handle: Path, boot: bytes = BOOT
) -> Iterator[tuple[int, list[Value]]]:
    names = [os.fsencode(part) for part in name.relative_to("/home").parts]
    relatives: list[Value] = []
    with ExitStack() as stack:
        fd = stack.enter_context(opened("/home"))
        relatives.append(key(handle, fd, boot))
        for part in names:
            fd = native.anchored_call(fd, part, DIR)
            stack.callback(os.close, fd)
            relatives.append(key(handle, fd, boot))
        value: list[Value] = [names, relatives]
        binding(value)
        yield fd, value


def read_marker(native: Native, fd: int) -> bytes:
    marker_dir = native.anchored_call(fd, META.encode(), DIR)
    try:
        entry = native.anchored_call(marker_dir, LOCATOR.encode())
        with os.fdopen(entry, "rb") as stream:
            return stream.read(193)
    finally:
        os.close(marker_dir)


def root_admission(
    path: Path,
    native: Native,
    handle: Path,
    row: tuple[bytes, bytes],
    boot: bytes = BOOT,
) -> bytes:
    intent_raw, expected_marker = row
    intent = codec.decode(intent_raw)
    assert isinstance(intent, list)
    parent_expected, leaf, stage_key = intent[5:8]
    identity = hashlib.sha256(INTENT_DOMAIN + intent_raw).digest()
    if leaf != os.fsencode(path.name):
        raise Refusal("LocationChanged")
    try:
        with bound(path.parent, native, handle, boot) as (parent, actual_binding):
            if actual_binding != parent_expected:
                raise Refusal("RecoveryRequired")
            root = native.anchored_call(parent, os.fsencode(path.name), DIR)
            try:
                raw = read_marker(native, root)
                if (
                    marker(raw) != (REPO, SPACE, TOKEN, identity)
                    or raw != expected_marker
                ):
                    raise Refusal("IdentityMismatch")
                if key(handle, root, boot) != stage_key:
                    raise Refusal("RecoveryRequired")
            finally:
                os.close(root)
        with bound(path, native, handle, boot) as (_, reopened):
            expected_chain = [*binding_chain(parent_expected), stage_key]
            if binding_chain(reopened) != expected_chain:
                raise Refusal("RecoveryRequired")
    except OSError as exc:
        raise Refusal("LocationChanged") from exc
    return identity


def wholly_absent(path: Path) -> None:
    assert not os.path.lexists(path)


def write_marker(root: Path, raw: bytes) -> None:
    metadata = root / META
    metadata.mkdir(mode=0o700)
    fd = os.open(metadata / LOCATOR, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o400)
    try:
        assert os.write(fd, raw) == len(raw)
        os.fsync(fd)
    finally:
        os.close(fd)
    flush_dir(metadata)
    flush_dir(root)


def binding_chain(value: Value) -> list[Value]:
    assert isinstance(value, list) and isinstance(value[1], list)
    return value[1]


def overlaps(a: Value, b: Value) -> bool:
    first, second = binding_chain(a), binding_chain(b)
    return first[-1] in second or second[-1] in first


def run(root: Path, native: Native, handle: Path) -> dict[str, object]:
    stage = root / STAGE
    stage.mkdir(mode=0o700)
    live = root / LEAF
    wholly_absent(live)
    with bound(root, native, handle) as (_, parent_binding), opened(stage) as fd:
        stage_key = key(handle, fd, BOOT)
    items: list[Value] = [
        11,
        1,
        REPO,
        SPACE,
        TOKEN,
        parent_binding,
        os.fsencode(LEAF),
        stage_key,
        EMPTY,
    ]
    intent = wire(items)
    intent_id = hashlib.sha256(INTENT_DOMAIN + intent).digest()
    good = wire([10, 1, REPO, SPACE, TOKEN, intent_id])
    # Independent tiny marker vector with fixed fields and its literal hash.
    norm = bytes.fromhex(
        "860a015820"
        + "72" * 32
        + "50"
        + "77" * 16
        + "50"
        + "00" * 16
        + "5820"
        + "69" * 32
    )
    assert norm == wire([10, 1, REPO, SPACE, bytes(16), b"i" * 32])
    assert (
        hashlib.sha256(MARKER_DOMAIN + norm).hexdigest()
        == "e68856289ea5c7be46199cbb5d546648f100a1556e6c75a0b38057e6da84cd0b"
    )
    write_marker(stage, good)
    for nonempty in (False, True):
        ignored = root / ("occupied" if nonempty else "empty")
        ignored.mkdir()
        if nonempty:
            (ignored / "foreign").write_bytes(b"retained external")
        destination = os.fsencode(ignored.name)
        with opened(root) as parent:
            refused(
                lambda target=destination: native.move(
                    parent, os.fsencode(STAGE), parent, target
                ),
                errno.EEXIST,
            )
        if nonempty:
            assert (ignored / "foreign").read_bytes() == b"retained external"
        assert (stage / META / LOCATOR).read_bytes() == good
    # One durable SQL owner with an unchanged intent/marker and a pending phase.
    db = root / "claims.sqlite"
    with closing(sqlite3.connect(db, autocommit=True)) as conn:
        conn.execute("PRAGMA synchronous=EXTRA")
        conn.execute(
            "CREATE TABLE claim(id BLOB PRIMARY KEY,space BLOB UNIQUE,root BLOB UNIQUE,"
            "intent BLOB,marker BLOB,phase INTEGER) STRICT"
        )
        conn.execute(
            "INSERT INTO claim VALUES(?,?,?,?,?,0)",
            (intent_id, SPACE, wire(stage_key), intent, good),
        )
        rejected(
            lambda: conn.execute(
                "INSERT INTO claim VALUES(?,?,?,?,?,0)",
                (b"x" * 32, b"x" * 16, wire(stage_key), intent, good),
            ),
            "invalid",
        )
    row = (intent, good)
    rejected(lambda: root_admission(live, native, handle, row), "LocationChanged")
    with opened(root) as parent:
        native.move(parent, os.fsencode(STAGE), parent, os.fsencode(LEAF))
    # Looks complete, but an interrupted writer has acknowledged nothing.
    assert root_admission(live, native, handle, row) == intent_id
    flush_parent = flush_dir
    with patch(
        __name__ + ".flush_dir", side_effect=OSError(errno.EIO, "fixture sync refusal")
    ):
        try:
            flush_dir(root)
        except OSError as exc:
            assert exc.errno == errno.EIO
        else:
            raise AssertionError("flush failure did not reach boundary")
    with closing(sqlite3.connect(db, autocommit=True)) as conn:
        assert conn.execute("SELECT phase FROM claim").fetchone() == (0,)
        assert set(live.iterdir()) == {live / META}
        flush_parent(root)
        conn.execute("UPDATE claim SET phase=1 WHERE id=? AND phase=0", (intent_id,))
    assert root_admission(live, native, handle, row) == intent_id
    assert (live / ".").stat() == live.stat()
    child_path, peer = live / "child", root / "peer"
    child_path.mkdir()
    peer.mkdir()
    with (
        bound(live, native, handle) as (_, live_binding),
        bound(child_path, native, handle) as (_, child_binding),
        bound(peer, native, handle) as (_, peer_binding),
    ):
        assert overlaps(live_binding, child_binding)
        assert overlaps(live_binding, live_binding)
        assert not overlaps(live_binding, peer_binding)
    rejected(
        lambda: root_admission(live, native, handle, row, bytes(16)), "RecoveryRequired"
    )
    altered = list(parent_binding)
    chain = codec.decode(wire(altered[1]))
    assert isinstance(chain, list)
    for element in chain:
        assert isinstance(element, list)
        element[2] = bytes(8)
    changed_mount = wire([*items[:5], [altered[0], chain], *items[6:]])
    rejected(
        lambda: root_admission(live, native, handle, (changed_mount, good)),
        "RecoveryRequired",
    )
    alias = root / "alias"
    alias.symlink_to(live, target_is_directory=True)
    with opened(root) as fd:
        refused(
            lambda: native.anchored_call(fd, b"alias", DIR), errno.ELOOP, errno.ENOTDIR
        )
    (root / "destination-parent").mkdir()
    new_parent = root / "relocated"
    live.rename(new_parent)
    wholly_absent(live)
    rejected(lambda: root_admission(live, native, handle, row), "LocationChanged")
    assert (new_parent / META / LOCATOR).read_bytes() == good
    live.mkdir()
    write_marker(live, good)
    rejected(lambda: root_admission(live, native, handle, row), "RecoveryRequired")

    locator = live / META / LOCATOR
    locator.rename(live / META / "retained-marker")
    rejected(lambda: root_admission(live, native, handle, row), "LocationChanged")
    locator.write_bytes(wire([10, 1, bytes(32), SPACE, TOKEN, intent_id]))
    rejected(lambda: root_admission(live, native, handle, row), "IdentityMismatch")
    locator.write_bytes(good)
    rejected(
        lambda: root_admission(live, native, handle, (intent, good + b"\0")),
        "IdentityMismatch",
    )
    locator.write_bytes(good + b"\0")
    rejected(lambda: root_admission(live, native, handle, row), "invalid")
    assert (new_parent / META / LOCATOR).read_bytes() == good
    assert (live / META / "retained-marker").read_bytes() == good
    assert (root / "occupied" / "foreign").read_bytes() == b"retained external"

    moved = root.with_name(root.name + "-renamed")
    root.rename(moved)
    rejected(lambda: root_admission(live, native, handle, row), "LocationChanged")
    moved.rename(root)
    return {
        "absent_install": True,
        "foreign_roots_preserved": True,
        "edge_checks": 18,
        "marker_bytes": len(norm),
        "marker_digest": hashlib.sha256(MARKER_DOMAIN + norm).hexdigest(),
        "changed_boot_mount": "RecoveryRequired",
        "sync": "injected EIO, pending retained",
    }


def main() -> None:
    library, handle = map(Path, sys.argv[1:3])
    parent = guard_root(Path(sys.argv[3]))
    with TemporaryDirectory(prefix="m23a1-attachment-", dir=parent) as fixture:
        print(json.dumps(run(Path(fixture), Native(library), handle)))


if __name__ == "__main__":
    main()
