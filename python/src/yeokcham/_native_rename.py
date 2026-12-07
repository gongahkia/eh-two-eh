"""Atomic directory-relative renames using native filesystem operations."""

import ctypes
import errno
import sys

from ._libc import checked, libc


def _rename(
    source: int, name: bytes, target: int, destination: bytes, *, exchange: bool
) -> None:
    try:
        if sys.platform == "linux":
            rename = libc.renameat2
            flags = 2 if exchange else 1  # RENAME_EXCHANGE, RENAME_NOREPLACE
        elif sys.platform == "darwin":
            rename = libc.renameatx_np
            rename.argtypes = [
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_uint,
            ]
            flags = 0x02 if exchange else 0x04  # RENAME_SWAP, RENAME_EXCL
        else:
            raise OSError(errno.ENOSYS, "atomic rename unavailable on this platform")
    except AttributeError as error:
        raise OSError(errno.ENOSYS, "native atomic rename unavailable") from error
    checked(rename(source, name, target, destination, flags))


def rename_noreplace(source: int, name: bytes, target: int, destination: bytes) -> None:
    _rename(source, name, target, destination, exchange=False)


def rename_exchange(source: int, name: bytes, target: int, destination: bytes) -> None:
    _rename(source, name, target, destination, exchange=True)
