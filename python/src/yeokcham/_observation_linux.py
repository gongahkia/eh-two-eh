"""Read-only Linux x86-64 ABI used by the restricted native observer."""

import ctypes
import errno
import os
import sys

from ._libc import checked, libc

# Verified against the installed Linux UAPI headers and the M2.1 C probe.
_SYS_OPENAT2 = 437
_RESOLVE = 0x08 | 0x04  # BENEATH and NO_SYMLINKS
_NO_XDEV = 0x01
PIN = getattr(os, "O_PATH", 0) | getattr(os, "O_NOFOLLOW", 0)
DIRECTORY = getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
REGULAR = (1 << 32) | getattr(os, "O_NOFOLLOW", 0)  # OPENAT2_REGULAR
BTRFS = 0x9123683E
TMPFS = 0x01021994
WRONG_TYPE = 134  # EFTYPE, returned by OPENAT2_REGULAR on Linux x86-64
_LIBC = libc
_LINUX_X86_64 = sys.platform == "linux" and os.uname().machine == "x86_64"


class _OpenHow(ctypes.Structure):
    _fields_ = [
        ("flags", ctypes.c_uint64),
        ("mode", ctypes.c_uint64),
        ("resolve", ctypes.c_uint64),
    ]


_OPENAT2 = (
    ctypes.CFUNCTYPE(
        ctypes.c_long,
        ctypes.c_long,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.POINTER(_OpenHow),
        ctypes.c_size_t,
        use_errno=True,
    )(("syscall", _LIBC))
    if _LINUX_X86_64
    else None
)
_OPEN_HOW_SIZE = ctypes.sizeof(_OpenHow)


def require_linux_abi() -> None:
    if not _LINUX_X86_64:
        raise OSError(errno.ENOSYS, "Linux x86-64 observation ABI unavailable")


def open_at(parent: int, name: bytes, flags: int, *, system_mount: bool = False) -> int:
    if _OPENAT2 is None:
        raise OSError(errno.ENOSYS, "Linux x86-64 openat2 ABI unavailable")
    how = _OpenHow(
        flags | os.O_CLOEXEC, 0, _RESOLVE if system_mount else _RESOLVE | _NO_XDEV
    )
    return checked(
        _OPENAT2(_SYS_OPENAT2, parent, name, ctypes.byref(how), _OPEN_HOW_SIZE)
    )


def filesystem(fd: int) -> int:
    require_linux_abi()
    # f_type is the first long of the x86-64 statfs ABI. The kernel struct
    # occupies 120 bytes on this profile. The buffer is aligned and oversized.
    result = (ctypes.c_long * 32)()
    checked(_LIBC.fstatfs(ctypes.c_int(fd), ctypes.byref(result)))
    return int(result[0])


def casefold(fd: int) -> bool:
    import array
    import fcntl

    require_linux_abi()
    flags = array.array("L", [0])
    fcntl.ioctl(fd, 0x80086601, flags, True)  # FS_IOC_GETFLAGS
    return bool(flags[0] & 0x40000000)  # FS_CASEFOLD_FL
