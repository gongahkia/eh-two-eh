"""Check runtime digest reuse against a newly opened binary descriptor."""

import _sqlite3
import hashlib
import os
from pathlib import Path

import pytest
from yeokcham import object_files


def test_runtime_hash_reuses_trusted_inode_and_checks_replacement(
    tmp_path, monkeypatch
):
    first = Path(_sqlite3.__file__)
    second = Path("/usr/bin/true")
    if os.geteuid() == 0 or any(
        not path.is_file() or path.stat().st_uid != 0 or path.stat().st_mode & 0o022
        for path in (first, second)
    ):
        pytest.skip("requires trusted system binaries and a non-root test process")
    alias = tmp_path / "binary"
    alias.symlink_to(first)
    calls = []
    actual = hashlib.file_digest

    def observed(file, digest):
        calls.append(os.fstat(file.fileno()).st_ino)
        return actual(file, digest)

    monkeypatch.setattr(hashlib, "file_digest", observed)
    monkeypatch.setattr(object_files, "_runtime_hashes", {})
    assert object_files._runtime_hash(first) == object_files._runtime_hash(first)
    system_calls = 1 if first.parent in object_files._SYSTEM_RUNTIME_DIRS else 2
    assert len(calls) == system_calls
    assert (
        object_files._runtime_hash(alias)
        == hashlib.sha256(first.read_bytes()).hexdigest()
    )
    assert (
        object_files._runtime_hash(alias)
        == hashlib.sha256(first.read_bytes()).hexdigest()
    )
    assert len(calls) == system_calls + 2
    alias.unlink()
    alias.symlink_to(second)
    assert (
        object_files._runtime_hash(alias)
        == hashlib.sha256(second.read_bytes()).hexdigest()
    )
    assert len(calls) == system_calls + 3 and calls[-2] != calls[-1]


def test_runtime_hash_rereads_user_owned_contents(tmp_path):
    path = tmp_path / "mutable.so"
    path.write_bytes(b"first")
    assert object_files._runtime_hash(path) == hashlib.sha256(b"first").hexdigest()
    path.write_bytes(b"later")
    assert object_files._runtime_hash(path) == hashlib.sha256(b"later").hexdigest()


def test_runtime_mount_scope_matches_exact_deepest_escaped_path():
    mounts = (
        "1 0 0:1 / / rw - ext4 /dev/root rw\n"
        "2 1 0:2 / /home rw - btrfs /dev/home rw\n"
        r"3 2 0:3 / /home/with\040space rw - tmpfs tmpfs rw"
        "\n"
        r"4 3 0:2 /existing /home/with\040space/nested rw - btrfs /dev/home rw"
    )
    for path, fs in (
        ("/", "ext4"),
        ("/homepage", "ext4"),
        ("/home", "btrfs"),
        ("/home/with space/file", "tmpfs"),
        ("/home/with space/nested/file", "btrfs"),
        ("/home/with space/nested-other", "tmpfs"),
    ):
        assert object_files._mount_filesystem(Path(path), mounts) == fs
