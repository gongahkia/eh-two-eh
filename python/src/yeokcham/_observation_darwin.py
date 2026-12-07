"""Restricted native observation on an explicitly selected APFS volume."""

import ctypes
import errno
import fcntl
import os
import stat
import struct
import sys
import unicodedata
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import UUID

from ._libc import checked, libc

# The selector values are internal to the observer on Darwin.
DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW
PIN = -1
REGULAR = -2
WRONG_TYPE = errno.EISDIR
_NOFOLLOW_ANY = 0x20000000
_LOCAL_NODEV = 0x1000 | 0x10
_UNSAFE_MOUNT = 0x00200000 | 0x20 | 0x01  # noowners, union, read-only
_PATH_SIZE = 1024
_CREATION_TIME = struct.Struct("=Iqq")


class _StatFS(ctypes.Structure):
    # __DARWIN_STRUCT_STATFS64 in the Apple Silicon SDK.
    _fields_ = [
        ("block_size", ctypes.c_uint32),
        ("io_size", ctypes.c_int32),
        ("counts", ctypes.c_uint64 * 5),
        ("fsid", ctypes.c_int32 * 2),
        ("owner", ctypes.c_uint32),
        ("type", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("subtype", ctypes.c_uint32),
        ("filesystem", ctypes.c_char * 16),
        ("mounted_on", ctypes.c_char * _PATH_SIZE),
        ("mounted_from", ctypes.c_char * _PATH_SIZE),
        ("extended_flags", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32 * 7),
    ]


def _mount(fd: int) -> _StatFS:
    if sys.platform != "darwin":
        raise OSError(errno.ENOSYS, "Darwin fstatfs ABI unavailable")
    result = _StatFS()
    checked(libc.fstatfs(ctypes.c_int(fd), ctypes.byref(result)))
    if (
        result.filesystem != b"apfs"
        or result.flags & _LOCAL_NODEV != _LOCAL_NODEV
        or result.flags & _UNSAFE_MOUNT
    ):
        raise OSError(
            errno.EOPNOTSUPP,
            "APFS pilot needs a writable local APFS volume with nodev and ownership enabled",
        )
    return result


def root_path() -> bytes:
    raw = os.environb.get(b"YEOKCHAM_APFS_VOLUME", b"")
    if not raw.startswith(b"/") or any(
        part in (b"", b".", b"..") for part in raw.split(b"/")[1:]
    ):
        raise OSError(
            errno.EOPNOTSUPP,
            "set YEOKCHAM_APFS_VOLUME to the canonical absolute APFS mount point",
        )
    return raw


def casefold(fd: int) -> bool:
    # _PC_CASE_SENSITIVE from Darwin unistd.h.
    return os.fpathconf(fd, 11) != 1


@contextmanager
def open_root() -> Iterator[int]:
    path = root_path()
    fd = os.open(path, DIRECTORY | os.O_CLOEXEC | _NOFOLLOW_ANY)
    try:
        if _mount(fd).mounted_on != path or casefold(fd):
            raise OSError(
                errno.EOPNOTSUPP,
                "select the mount point of a case-sensitive APFS volume",
            )
        yield fd
    finally:
        os.close(fd)


def valid_name(name: bytes) -> bool:
    try:
        text = name.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return text == unicodedata.normalize("NFC", text)


def _fd_name(fd: int) -> bytes:
    path = fcntl.fcntl(fd, 50, bytes(_PATH_SIZE))  # F_GETPATH
    return path.split(b"\0", 1)[0].rsplit(b"/", 1)[-1]


def open_at(parent: int, name: bytes, flags: int, *, system_mount: bool = False) -> int:
    if system_mount or b"/" in name or name in (b"", b"..") or b"\0" in name:
        raise OSError(errno.EINVAL, "expected one APFS path component")
    if not valid_name(name):
        raise OSError(errno.EOPNOTSUPP, "APFS pilot requires NFC UTF-8 names", name)
    device = os.fstat(parent).st_dev
    if flags != DIRECTORY:
        # Darwin has no regular-only open. Verify nodev before an open that
        # could race with a device node, and use NONBLOCK for a substituted FIFO.
        _mount(parent)
        mode = os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
        if not (stat.S_ISREG(mode) or (flags == PIN and stat.S_ISDIR(mode))):
            raise OSError(
                errno.EOPNOTSUPP,
                "APFS pilot requires ordinary files and directories",
                name,
            )
    opened = os.open(
        name,
        (
            DIRECTORY
            if flags == DIRECTORY
            else os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
        )
        | os.O_CLOEXEC,
        dir_fd=parent,
    )
    try:
        found = os.fstat(opened)
        if found.st_dev != device:
            raise OSError(errno.EXDEV, "crossed the APFS volume", name)
        if flags != DIRECTORY and not (
            stat.S_ISREG(found.st_mode)
            or (flags == PIN and stat.S_ISDIR(found.st_mode))
        ):
            raise OSError(errno.EAGAIN, "APFS entry type changed", name)
        if name != b"." and _fd_name(opened) != name:
            raise OSError(
                errno.EOPNOTSUPP, "APFS name resolves to a different spelling", name
            )
    except BaseException:
        os.close(opened)
        raise
    return opened


def check_path(path: Path) -> None:
    """Check existing directories and the exact spelling of the missing suffix."""
    root = Path(os.fsdecode(root_path()))
    if not path.is_relative_to(root):
        raise OSError(
            errno.EXDEV, "workspace and state must be below YEOKCHAM_APFS_VOLUME"
        )
    parts = tuple(os.fsencode(part) for part in path.relative_to(root).parts)
    if any(part in (b".", b"..") or not valid_name(part) for part in parts):
        raise OSError(
            errno.EINVAL, "APFS pilot requires canonical paths and NFC UTF-8 names"
        )
    with ExitStack() as descriptors:
        fd = descriptors.enter_context(open_root())
        for part in parts:
            try:
                fd = open_at(fd, part, DIRECTORY)
            except FileNotFoundError:
                break
            descriptors.callback(os.close, fd)


def boot_id() -> bytes:
    if sys.platform != "darwin":
        raise OSError(errno.ENOSYS, "Darwin boot identity unavailable")
    value = ctypes.create_string_buffer(37)
    size = ctypes.c_size_t(len(value))
    checked(
        libc.sysctlbyname(
            b"kern.bootsessionuuid",
            value,
            ctypes.byref(size),
            None,
            ctypes.c_size_t(0),
        )
    )
    return UUID(value.value.decode("ascii")).bytes


def identity(fd: int, info: os.stat_result) -> tuple[bytes, bytes]:
    mount = bytes(_mount(fd).fsid)
    # ATTR_CMN_CRTIME. The response is a uint32 length and a 64-bit timespec
    # aligned on a four-byte boundary. Python's Darwin stat loses precision.
    request = ctypes.create_string_buffer(
        struct.pack("=HHIIIII", 5, 0, 0x200, 0, 0, 0, 0)
    )
    response = ctypes.create_string_buffer(_CREATION_TIME.size)
    checked(
        libc.fgetattrlist(
            ctypes.c_int(fd),
            request,
            response,
            ctypes.c_size_t(len(response)),
            ctypes.c_ulong(0),
        )
    )
    length, seconds, nanoseconds = _CREATION_TIME.unpack(response)
    birth = seconds * 1_000_000_000 + nanoseconds
    if (
        length != len(response)
        or not 0 <= nanoseconds < 1_000_000_000
        or not -(1 << 63) <= birth < 1 << 63
        or not birth
        or mount == bytes(8)
    ):
        raise OSError(errno.EOPNOTSUPP, "APFS object identity unavailable")
    return mount, struct.pack("!Qq", info.st_ino, birth)
