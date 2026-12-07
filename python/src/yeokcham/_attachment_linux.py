"""Read-only attachment placement evidence for the native profiles."""

import ctypes
import errno
import fcntl
import os
import stat
import struct
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal
from uuid import UUID

from . import _observation_darwin as apfs
from . import _observation_linux as btrfs
from . import observation as obs
from ._libc import checked, libc
from ._native_observation import files
from .attachment_control import (
    AttachmentBinding,
    AttachmentClaim,
    AttachmentSeal,
    NativeKey,
)
from .object_files import StoreError, private_stat

_AT_EMPTY_PATH = 0x1000
_STATX_INO = 0x0100
_STATX_MNT_ID_UNIQUE = 0x4000
_BTRFS_IOC_FS_INFO = 0x8400941F
_BTRFS_IOC_GET_SUBVOL_INFO = 0x81F8943C
_META = b".yeokcham-v2"
_MARKER = b"attachment.cbor"


class Placement(StrEnum):
    NO_CLAIM = "NoClaim"
    NO_SEAL = "NoSeal"
    STAGING = "MatchingStage"
    DESTINATION = "MatchingDestination"
    CHANGED_LOCATION = "ChangedLocation"
    FOREIGN_OR_SUBSTITUTED = "ForeignOrSubstituted"
    RECOVERY_REQUIRED = "RecoveryRequired"


class _Mismatch(Exception):
    def __init__(self, placement: Placement):
        self.placement = placement


@dataclass(frozen=True)
class StableBtrfsIdentity:
    filesystem_uuid: bytes
    subvolume_uuid: bytes
    kind: Literal[0, 1, 2]
    handle: bytes


class _FileHandle(ctypes.Structure):
    _fields_ = [
        ("size", ctypes.c_uint),
        ("kind", ctypes.c_int),
        ("payload", ctypes.c_ubyte * 128),
    ]


def boot_id() -> bytes:
    if sys.platform == "darwin":
        return apfs.boot_id()
    return UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()).bytes


def _mount_bytes(mount: int) -> bytes:
    return mount.to_bytes(8, "big")


def _key(fd: int, boot: bytes, *, allow_symlink: bool = False) -> NativeKey:
    if sys.platform == "darwin":
        info = os.fstat(fd)
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise _Mismatch(Placement.FOREIGN_OR_SUBSTITUTED)
        mount, handle = apfs.identity(fd, info)
        return NativeKey(
            boot,
            mount,
            os.major(info.st_dev),
            os.minor(info.st_dev),
            2 if stat.S_ISDIR(info.st_mode) else 0,
            handle,
            1,
        )
    btrfs.require_linux_abi()
    # Linux x86-64 statx has a 256-byte, uint64-aligned result. Verify
    # the mask and cross-check the inode and device on the same descriptor.
    result = (ctypes.c_uint64 * 32)()
    mask = _STATX_INO | _STATX_MNT_ID_UNIQUE
    checked(libc.statx(fd, b"", _AT_EMPTY_PATH, mask, ctypes.byref(result)))
    (found,) = struct.unpack_from("=I", result)
    (inode,) = struct.unpack_from("=Q", result, 0x20)
    major, minor, mount = struct.unpack_from("=IIQ", result, 0x88)
    info = os.fstat(fd)
    if found & mask != mask or (inode, major, minor) != (
        info.st_ino,
        os.major(info.st_dev),
        os.minor(info.st_dev),
    ):
        raise _Mismatch(Placement.RECOVERY_REQUIRED)
    kind: Literal[0, 1, 2]
    if stat.S_ISREG(info.st_mode):
        kind = 0
    elif stat.S_ISDIR(info.st_mode):
        kind = 2
    elif allow_symlink and stat.S_ISLNK(info.st_mode):
        kind = 1
    else:
        raise _Mismatch(Placement.FOREIGN_OR_SUBSTITUTED)
    handle, mount_id = _FileHandle(size=128), ctypes.c_int()
    checked(
        libc.name_to_handle_at(
            fd,
            b"",
            ctypes.byref(handle),
            ctypes.byref(mount_id),
            _AT_EMPTY_PATH,
        )
    )
    if (handle.size, handle.kind) != (20, 77):
        raise _Mismatch(Placement.RECOVERY_REQUIRED)
    return NativeKey(
        boot,
        _mount_bytes(mount),
        major,
        minor,
        kind,
        bytes(handle.payload[:20]),
    )


def stable_btrfs_identity(fd: int) -> StableBtrfsIdentity:
    """Read rebind evidence from an open ordinary directory or file descriptor."""
    if btrfs.filesystem(fd) != btrfs.BTRFS:
        raise _Mismatch(Placement.RECOVERY_REQUIRED)
    native = _key(fd, boot_id())
    # linux/btrfs.h x86-64 ioctl layouts. The file handle carries the object
    # generation, and the subvolume UUID distinguishes snapshots and clones.
    volume = bytearray(504)
    filesystem = bytearray(1024)
    fcntl.ioctl(fd, _BTRFS_IOC_FS_INFO, filesystem)
    fcntl.ioctl(fd, _BTRFS_IOC_GET_SUBVOL_INFO, volume)
    fsid, uuid = bytes(filesystem[16:32]), bytes(volume[296:312])
    (tree,) = struct.unpack_from("=Q", volume)
    inode, subvolume, generation = struct.unpack("=QQI", native.handle)
    if (
        fsid == bytes(16)
        or uuid == bytes(16)
        or inode != os.fstat(fd).st_ino
        or subvolume != tree
        or generation == 0
    ):
        raise _Mismatch(Placement.RECOVERY_REQUIRED)
    return StableBtrfsIdentity(fsid, uuid, native.kind, native.handle)


def stable_volume(first: int, *others: int) -> tuple[bytes, bytes]:
    if sys.platform == "darwin":
        # This profile binds to a single boot and mounted instance.
        raise _Mismatch(Placement.RECOVERY_REQUIRED)

    def identity(fd: int) -> tuple[bytes, bytes]:
        result = stable_btrfs_identity(fd)
        return result.filesystem_uuid, result.subvolume_uuid

    volume = identity(first)
    if any(identity(fd) != volume for fd in others):
        raise _Mismatch(Placement.RECOVERY_REQUIRED)
    return volume


@contextmanager
def _anchor_chain(
    binding: AttachmentBinding,
    boot: bytes,
    protected: frozenset[obs.NativeIdentity],
) -> Iterator[tuple[int, ...]]:
    with obs._binding(binding.components, protected) as chain:
        for fd, expected in zip(chain[1:], binding.keys, strict=True):
            actual = _key(fd, boot)
            if actual.scope != expected.scope:
                raise _Mismatch(Placement.RECOVERY_REQUIRED)
            if actual != expected:
                raise _Mismatch(Placement.CHANGED_LOCATION)
        private_stat(chain[-1], directory=True)
        yield chain


@contextmanager
def _anchor(
    binding: AttachmentBinding,
    boot: bytes,
    protected: frozenset[obs.NativeIdentity],
) -> Iterator[int]:
    with _anchor_chain(binding, boot, protected) as chain:
        yield chain[-1]


def _present(parent: int, name: bytes) -> bool:
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


@contextmanager
def _marker_evidence(
    fd: int,
    boot: bytes,
    expected: AttachmentSeal,
    *,
    adopted: bool = False,
) -> Iterator[tuple[int, int]]:
    if adopted:
        _adoptable_directory(fd)
    else:
        private_stat(fd, directory=True)
    if _key(fd, boot) != expected.root:
        raise _Mismatch(Placement.FOREIGN_OR_SUBSTITUTED)
    with (
        obs._fd(files.open_at(fd, _META, files.DIRECTORY)) as metadata,
        _sealed_marker(metadata, boot, expected) as marker,
    ):
        yield marker, metadata


def _adoptable_directory(fd: int) -> None:
    info = os.fstat(fd)
    mode = stat.S_IMODE(info.st_mode)
    if info.st_uid != os.geteuid() or mode & 0o700 != 0o700 or mode & 0o7022:
        raise _Mismatch(Placement.FOREIGN_OR_SUBSTITUTED)


@contextmanager
def _sealed_marker(
    metadata: int, boot: bytes, expected: AttachmentSeal
) -> Iterator[int]:
    private_stat(metadata, directory=True)
    with obs._fd(files.open_at(metadata, _MARKER, files.REGULAR)) as marker:
        info = os.fstat(marker)
        if (
            info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o400
            or info.st_nlink != 1
            or info.st_size != len(expected.marker)
            or _key(metadata, boot) != expected.metadata
            or _key(marker, boot) != expected.marker_key
            or os.read(marker, 193) != expected.marker
        ):
            raise _Mismatch(Placement.FOREIGN_OR_SUBSTITUTED)
        with os.scandir(metadata) as entries:
            first = next(entries, None)
            if (
                first is None
                or os.fsencode(first.name) != _MARKER
                or next(entries, None)
            ):
                raise _Mismatch(Placement.FOREIGN_OR_SUBSTITUTED)
        if obs._stamp(os.fstat(marker)) != obs._stamp(info):
            raise _Mismatch(Placement.FOREIGN_OR_SUBSTITUTED)
        yield marker


def _read_slot(parent: int, name: bytes, boot: bytes, seal: AttachmentSeal) -> None:
    try:
        with (
            obs._fd(files.open_at(parent, name, files.DIRECTORY)) as root,
            _marker_evidence(root, boot, seal),
        ):
            pass
    except StoreError as error:
        raise _Mismatch(Placement.FOREIGN_OR_SUBSTITUTED) from error
    except OSError as error:
        if error.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, files.WRONG_TYPE):
            raise _Mismatch(Placement.FOREIGN_OR_SUBSTITUTED) from error
        raise


def inspect(
    claim: AttachmentClaim,
    seal: AttachmentSeal,
    protected: frozenset[obs.NativeIdentity],
) -> Placement:
    """Compare current placement twice. Both matches are diagnostic only."""
    try:
        boot = boot_id()
        if boot != seal.root.boot:
            return Placement.RECOVERY_REQUIRED
        stage_name = claim.token.hex().encode("ascii")
        observed = None
        for _ in range(2):
            with (
                _anchor(claim.parent, boot, protected) as parent,
                _anchor(claim.staging, boot, protected) as staging,
            ):
                live = _present(parent, claim.leaf)
                staged = _present(staging, stage_name)
                if claim.adopted is not None:
                    if not live:
                        return Placement.CHANGED_LOCATION
                    with obs._fd(
                        files.open_at(parent, claim.leaf, files.DIRECTORY)
                    ) as root:
                        if _key(root, boot) != claim.adopted:
                            return Placement.FOREIGN_OR_SUBSTITUTED
                        _adoptable_directory(root)
                        if _present(root, _META):
                            if staged:
                                return Placement.FOREIGN_OR_SUBSTITUTED
                            with _marker_evidence(root, boot, seal, adopted=True):
                                current = Placement.DESTINATION
                        elif staged:
                            with (
                                obs._fd(
                                    files.open_at(staging, stage_name, files.DIRECTORY)
                                ) as marker_parent,
                                _sealed_marker(marker_parent, boot, seal),
                            ):
                                current = Placement.STAGING
                        else:
                            return Placement.CHANGED_LOCATION
                    if observed is not None and observed is not current:
                        return Placement.CHANGED_LOCATION
                    observed = current
                    continue
                if not live and not staged:
                    return Placement.CHANGED_LOCATION
                if live and staged:
                    return Placement.FOREIGN_OR_SUBSTITUTED
                if live:
                    _read_slot(parent, claim.leaf, boot, seal)
                    current = Placement.DESTINATION
                else:
                    _read_slot(staging, stage_name, boot, seal)
                    current = Placement.STAGING
                if observed is not None and observed is not current:
                    return Placement.CHANGED_LOCATION
                observed = current
        assert observed is not None
        return observed
    except _Mismatch as error:
        return error.placement
    except obs._Refusal as error:
        if error.code in ("InvalidRoot", "Unstable", "Scope"):
            return Placement.CHANGED_LOCATION
        return Placement.RECOVERY_REQUIRED
    except (OSError, StoreError, ValueError):
        return Placement.RECOVERY_REQUIRED
