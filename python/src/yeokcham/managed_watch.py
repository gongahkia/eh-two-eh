"""Linux directory hints. Only the attached observer authorizes a Save."""

import ctypes
import os
import select
import struct
from collections.abc import Iterator
from contextlib import contextmanager

from .observation import NativeIdentity, RawPath, _fd

_LIBC = ctypes.CDLL(None, use_errno=True)
_EVENT = struct.Struct("iIII")
_OVERFLOW = 0x4000
_IGNORED = 0x8000
# modify, attrib, close-write, move, create, delete, directory move/delete
_MASK = 0x00000FCE | 0x01000000 | 0x04000000
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC

WatchTree = tuple[bytes, tuple[tuple[RawPath, NativeIdentity], ...]]


def _syscall(result: int) -> int:
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return result


@contextmanager
def _directory(root: int, parts: RawPath) -> Iterator[int]:
    if not parts:
        yield root
        return
    with (
        _fd(os.open(parts[0], _DIRECTORY, dir_fd=root)) as child,
        _directory(child, parts[1:]) as target,
    ):
        yield target


class DirectoryHints[K]:
    """Track verified directory identities and return only opaque dirty keys."""

    def __init__(self) -> None:
        self.descriptor = _syscall(_LIBC.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC))
        self.watches: dict[int, set[K]] = {}
        self.jobs: dict[K, set[int]] = {}

    def close(self) -> None:
        os.close(self.descriptor)

    def wait(self, seconds: float) -> None:
        select.select([self.descriptor], [], [], seconds)

    def forget(self, key: K, obsolete: set[int] | None = None) -> None:
        previous = self.jobs.pop(key, set()) if obsolete is None else obsolete
        for watch in previous:
            owners = self.watches.get(watch)
            if owners is not None:
                owners.discard(key)
                if not owners:
                    del self.watches[watch]
                    _LIBC.inotify_rm_watch(self.descriptor, watch)

    def replace(self, key: K, observed: WatchTree) -> None:
        root, directories = observed
        current: set[int] = set()
        try:
            with _fd(os.open(root, _DIRECTORY)) as base:
                for parts, identity in directories:
                    try:
                        with _directory(base, parts) as fd:
                            info = os.fstat(fd)
                            if (info.st_dev, info.st_ino) != identity:
                                continue
                            watch = _syscall(
                                _LIBC.inotify_add_watch(
                                    self.descriptor,
                                    f"/proc/self/fd/{fd}".encode(),
                                    _MASK,
                                )
                            )
                        current.add(watch)
                        self.watches.setdefault(watch, set()).add(key)
                    except OSError:
                        continue
        except OSError:
            pass
        self.forget(key, self.jobs.get(key, set()) - current)
        self.jobs[key] = current

    def drain(self) -> tuple[bool, set[K]]:
        dirty: set[K] = set()
        overflow = False
        # bound work per pass even when a build continually writes files.
        for _ in range(4):
            try:
                data = os.read(self.descriptor, 65536)
            except BlockingIOError:
                break
            offset = 0
            while offset < len(data):
                watch, mask, _, length = _EVENT.unpack_from(data, offset)
                offset += _EVENT.size + length
                if mask & _OVERFLOW:
                    overflow = True
                elif mask & _IGNORED:
                    owners = self.watches.pop(watch, set())
                    dirty.update(owners)
                    for owner in owners:
                        self.jobs[owner].discard(watch)
                else:
                    dirty.update(self.watches.get(watch, ()))
        return overflow, dirty
