"""Bounded, read-only observation and detached canonical object construction."""

import errno
import hashlib
import os
import platform
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass
from typing import Literal

from . import _observation_darwin as apfs
from . import _observation_linux as btrfs
from . import codec, content
from ._native_observation import files as native
from .attachment_control import NativeKey
from .errors import Code, ContentError
from .identities import ContentId, SnapshotId, StoredObjectId, TreeId
from .ignore_rules import (
    IgnoreBudget,
    IgnoreRule,
    IgnoreSyntax,
    parse_rules,
    winner,
)

RawPath = tuple[bytes, ...]
FixedRules = dict[RawPath, bytes]
_ExpectedContents = dict[RawPath, tuple[ContentId, bytes]]
NativeIdentity = tuple[int, int]
Resolver = Callable[[StoredObjectId], bytes | None]
_Bind = Callable[[], AbstractContextManager[tuple[int, ...]]]
ObservationCode = Literal[
    "InvalidRoot",
    "Scope",
    "UnsupportedNative",
    "PermissionDenied",
    "ObservationIO",
    "IgnoreUnsupported",
    "Unstable",
]
_RESERVED = {b".yeokcham", b".yeokcham-v2"}
_STORE_MARKERS = {b"FORMAT", b"metadata.sqlite3"}
_IGNORE = b".yeokchamignore"
_ATTEMPTS = 3


@dataclass(frozen=True)
class ObservationLimits:
    depth: int = 64
    entries: int = 8192
    path_bytes: int = 4 * 1024 * 1024
    source_bytes: int = 64 * 1024 * 1024
    object_bytes: int = 80 * 1024 * 1024
    objects: int = 16384

    def __post_init__(self) -> None:
        for field, ceiling in (
            ("depth", 64),
            ("entries", 10000),
            ("path_bytes", 4 * 1024 * 1024),
            ("source_bytes", 100 * 1024 * 1024),
            ("object_bytes", 128 * 1024 * 1024),
            ("objects", 32768),
        ):
            value = getattr(self, field)
            if type(value) is not int or not 0 <= value <= ceiling:
                raise ValueError(f"{field} must be between zero and {ceiling}")


DEFAULT_LIMITS = ObservationLimits()
MEDIUM_LIMITS = ObservationLimits(
    entries=10000,
    source_bytes=100 * 1024 * 1024,
    object_bytes=128 * 1024 * 1024,
    objects=32768,
)


@dataclass(frozen=True)
class NativeStamp:
    device: int
    inode: int
    mode: int
    links: int
    size: int
    modified_ns: int
    changed_ns: int

    @property
    def identity(self) -> NativeIdentity:
        return self.device, self.inode


@dataclass(frozen=True)
class ObservedEntry:
    path: RawPath
    stamp: NativeStamp
    byte_digest: bytes | None
    key: NativeKey | None = None


@dataclass(frozen=True)
class ObservationEvidence:
    root_path: bytes
    root: NativeStamp
    started_ns: int
    finished_ns: int
    elapsed_ns: int
    attempts: int
    entries: tuple[ObservedEntry, ...]
    ancestry: tuple[NativeIdentity, ...] = ()
    root_key: NativeKey | None = None
    omitted: tuple[RawPath, ...] = ()


@dataclass(frozen=True)
class _CapturedContent:
    identity: ContentId
    digest: bytes
    size: int
    frames: tuple[tuple[StoredObjectId, int], ...]


_CapturedContents = dict[RawPath, _CapturedContent]


@dataclass(frozen=True)
class ObservedDirectory:
    snapshot: SnapshotId
    evidence: ObservationEvidence
    resolve: Resolver
    objects: tuple[StoredObjectId, ...] | None = None
    _contents: _CapturedContents | None = None
    _reused_contents: bool = False
    _encoded_manifests: frozenset[ContentId] = frozenset()


@dataclass(frozen=True)
class ObservationRefused:
    code: ObservationCode | Code
    path: RawPath
    attempts: int
    detail: str

    def describe(self) -> str:
        location = (
            repr(os.fsdecode(b"/".join(self.path))) if self.path else "project root"
        )
        return f"{self.detail} at {location}"


class _Refusal(Exception):
    def __init__(self, code: ObservationCode | Code, path: RawPath, detail: str):
        self.code = code
        self.path = path
        super().__init__(detail)


@contextmanager
def _fd(fd: int) -> Iterator[int]:
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _operation(path: RawPath, *, binding: bool = False) -> Iterator[None]:
    try:
        yield
    except OSError as error:
        code: ObservationCode
        match error.errno:
            case errno.EACCES | errno.EPERM:
                code = "PermissionDenied"
            case (
                errno.EXDEV
                | errno.ENOSYS
                | errno.EOPNOTSUPP
                | errno.ENOTTY
                | errno.EINVAL
            ):
                code = "UnsupportedNative"
            case errno.EAGAIN | errno.ESTALE:
                code = "Unstable"
            case (
                errno.ENOENT
                | errno.ENOTDIR
                | errno.ELOOP
                | native.WRONG_TYPE
                | errno.EISDIR
            ):
                code = "InvalidRoot" if binding else "Unstable"
            case _:
                code = "ObservationIO"
        raise _Refusal(code, path, str(error)) from error


def _runtime() -> None:
    if (
        sys.platform == "darwin"
        and platform.machine() == "arm64"
        and sys.version_info >= (3, 13)
    ):
        return
    if (
        sys.platform != "linux"
        or platform.machine() != "x86_64"
        or sys.version_info[:3] != (3, 14, 8)
    ):
        raise _Refusal(
            "UnsupportedNative", (), "restricted Linux x86-64 CPython profile"
        )


def _valid_name(name: bytes, max_name: int) -> bool:
    return (
        0 < len(name) <= max_name
        and name not in (b".", b"..")
        and b"/" not in name
        and b"\0" not in name
    )


def native_root() -> bytes:
    with _operation((), binding=True):
        return apfs.root_path() if sys.platform == "darwin" else b"/home"


def native_path(parts: RawPath) -> bytes:
    return b"/".join((native_root(), *parts))


def _components(root: bytes) -> RawPath:
    prefix = native_root() + b"/"
    if type(root) is not bytes or len(root) > 4095 or not root.startswith(prefix):
        raise _Refusal(
            "InvalidRoot", (), f"expected absolute raw path below {os.fsdecode(prefix)}"
        )
    parts = tuple(root[len(prefix) :].split(b"/"))
    if len(parts) > 64 or any(not _valid_name(name, 255) for name in parts):
        raise _Refusal("InvalidRoot", (), "invalid root components")
    if _RESERVED.intersection(parts):
        raise _Refusal("Scope", (), "reserved metadata component in root")
    return parts


def _stamp(info: os.stat_result) -> NativeStamp:
    return NativeStamp(
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _same(actual: NativeStamp, expected: NativeStamp, path: RawPath) -> None:
    if actual != expected:
        raise _Refusal("Unstable", path, "native identity or attributes changed")


def _name_max(fd: int, path: RawPath) -> int:
    size = os.fpathconf(fd, "PC_NAME_MAX")
    if not 0 < size <= 255:
        raise _Refusal("UnsupportedNative", path, "unsupported NAME_MAX")
    return size


def _present(fd: int, name: bytes) -> bool:
    try:
        with _fd(native.open_at(fd, name, native.PIN)):
            return True
    except FileNotFoundError:
        return False


def _reserved(names: set[bytes], path: RawPath) -> None:
    if _RESERVED.intersection(names) or _STORE_MARKERS <= names:
        raise _Refusal("Scope", path, "managed metadata within observation scope")


def _check_ancestor(fd: int, protected: frozenset[NativeIdentity]) -> None:
    if _stamp(os.fstat(fd)).identity in protected:
        raise _Refusal("Scope", (), "root overlaps protected private storage")
    _reserved({name for name in _RESERVED | _STORE_MARKERS if _present(fd, name)}, ())


@contextmanager
def _binding(
    parts: RawPath, protected: frozenset[NativeIdentity]
) -> Iterator[tuple[int, ...]]:
    with ExitStack() as cleanup:
        with _operation((), binding=True):
            system = cleanup.enter_context(_fd(os.open(b"/", native.DIRECTORY)))
            if sys.platform == "darwin":
                home = cleanup.enter_context(apfs.open_root())
                initial = _stamp(os.fstat(home))
            else:
                _check_ancestor(system, protected)
                home = cleanup.enter_context(
                    _fd(
                        btrfs.open_at(
                            system, b"home", btrfs.DIRECTORY, system_mount=True
                        )
                    )
                )
                initial = _stamp(os.fstat(home))
                if (
                    btrfs.filesystem(home) != btrfs.BTRFS
                    or initial.inode != 256
                    or not os.fstatvfs(home).f_flag & os.ST_NOATIME
                ):
                    raise _Refusal(
                        "UnsupportedNative", (), "expected local noatime Btrfs /home"
                    )
            chain = [system, home]
            for name in parts:
                parent = chain[-1]
                _check_ancestor(parent, protected)
                if native.casefold(parent):
                    raise _Refusal(
                        "UnsupportedNative", (), "casefold binding directory"
                    )
                if not _valid_name(name, _name_max(parent, ())):
                    raise _Refusal("InvalidRoot", (), "root component exceeds NAME_MAX")
                child = cleanup.enter_context(
                    _fd(native.open_at(parent, name, native.DIRECTORY))
                )
                if os.fstat(child).st_dev != initial.device:
                    raise _Refusal(
                        "UnsupportedNative", (), "root crosses native volume"
                    )
                chain.append(child)
            _check_ancestor(chain[-1], protected)
        yield tuple(chain)


def _recheck_binding(
    original: tuple[int, ...],
    bind: _Bind,
) -> None:
    try:
        with bind() as fresh:
            for a, b in zip(original, fresh, strict=True):
                if _stamp(os.fstat(a)).identity != _stamp(os.fstat(b)).identity:
                    raise _Refusal(
                        "Unstable", (), "root or ancestor changed its name binding"
                    )
    except _Refusal as error:
        if error.code == "InvalidRoot":
            raise _Refusal(
                "Unstable", (), "admitted root binding is no longer available"
            ) from error
        raise


class _Detached:
    """Bounded object index with an optional request-local spool."""

    def __init__(self, fd: int | None, limits: ObservationLimits):
        self.fd: int | None = fd
        self.limits = limits
        self.size = 0
        self.end = 0
        self.offsets: dict[StoredObjectId, tuple[int | None, int]] = {}

    def descriptor(self) -> int:
        if self.fd is None:
            raise ValueError("detached observation is closed")
        return self.fd

    def _admit(self, identity: StoredObjectId, length: int) -> None:
        if identity in self.offsets:
            if length != self.offsets[identity][1]:
                raise _Refusal(Code.INTEGRITY, (), "observed object length changed")
            return
        end = self.size + length
        if end > self.limits.object_bytes or len(self.offsets) >= self.limits.objects:
            raise _Refusal(Code.RESOURCE_LIMIT, (), "detached object budget")
        self.offsets[identity] = None, length
        self.size = end

    def reference(self, frames: tuple[tuple[StoredObjectId, int], ...]) -> None:
        for identity, length in frames:
            self._admit(identity, length)

    def put(self, identity: StoredObjectId, raw: bytes) -> None:
        self._admit(identity, len(raw))
        if self.offsets[identity][0] is not None:
            return
        start = self.end
        if self.fd is not None:
            view = memoryview(raw)
            while view:
                written = os.pwrite(self.fd, view, self.end)
                if not written:
                    raise OSError(errno.EIO, "detached spool write made no progress")
                self.end += written
                view = view[written:]
        self.offsets[identity] = start, len(raw)

    def get(self, identity: StoredObjectId) -> bytes | None:
        fd = self.descriptor()
        record = self.offsets.get(identity)
        if record is None:
            return None
        offset, length = record
        if offset is None:
            return None
        raw = os.pread(fd, length, offset)
        if len(raw) != length:
            raise ContentError(Code.INTEGRITY, "detached object truncated")
        return raw


@contextmanager
def _spool(system: int, limits: ObservationLimits) -> Iterator[_Detached]:
    if sys.platform == "darwin":
        with _operation(()), tempfile.TemporaryFile(dir="/private/tmp") as scratch:
            detached = _Detached(scratch.fileno(), limits)
            try:
                yield detached
            finally:
                detached.fd = None
        return
    with (
        _operation(()),
        _fd(
            btrfs.open_at(system, b"tmp", btrfs.DIRECTORY, system_mount=True)
        ) as temporary,
    ):
        if btrfs.filesystem(temporary) != btrfs.TMPFS:
            raise _Refusal("UnsupportedNative", (), "expected system tmpfs for spool")
        descriptor = os.open(
            b".",
            os.O_TMPFILE | os.O_RDWR | os.O_EXCL | os.O_CLOEXEC,
            0o600,
            dir_fd=temporary,
        )
    with _fd(descriptor):
        detached = _Detached(descriptor, limits)
        try:
            yield detached
        finally:
            detached.fd = None


def _feeds(fd: int, size: int, path: RawPath) -> Iterator[bytes]:
    count = 0
    while data := os.read(fd, min(65536, size - count + 1)):
        count += len(data)
        if count > size:
            raise _Refusal("Unstable", path, "file exceeded its observed length")
        yield data
    if count != size:
        raise _Refusal("Unstable", path, "source ended before its observed length")


def _inert_ignore(data: bytes) -> bool:
    for raw in data.split(b"\n"):
        line = raw.removesuffix(b"\r").rstrip(b" ")
        if b"\0" in line or (line and not line.startswith(b"#")):
            return False
    return True


class _Scan:
    def __init__(
        self,
        detached: _Detached,
        device: int,
        protected: frozenset[NativeIdentity],
        root_metadata: bytes | None = None,
        native_key: Callable[[int], NativeKey] | None = None,
        use_ignore_rules: bool = False,
        copy_ignore_bytes: bool = False,
        fixed_rules: FixedRules | None = None,
        alternate_rules: FixedRules | None = None,
        discover_rules: bool = False,
        expected_contents: _ExpectedContents | None = None,
        known_contents: _CapturedContents | None = None,
    ):
        self.detached = detached
        self.limits = detached.limits
        self.device = device
        self.protected = protected
        self.root_metadata = root_metadata
        self.native_key = native_key
        self.use_ignore_rules = use_ignore_rules
        self.copy_ignore_bytes = copy_ignore_bytes
        self.fixed_rules = fixed_rules
        self.alternate_rules = alternate_rules
        self.discover_rules = discover_rules
        self.expected_contents = expected_contents
        self.known_contents = known_contents
        self.captured_contents: _CapturedContents | None = (
            None if known_contents is None else {}
        )
        self.reused_contents = False
        self.encoded_manifests: set[ContentId] = set()
        self.rule_digests: dict[RawPath, bytes] = {}
        self.ignore_budget = IgnoreBudget()
        self.evidence: dict[RawPath, ObservedEntry] = {}
        self.memberships: dict[RawPath, tuple[bytes, ...]] = {}
        self.omitted: set[RawPath] = set()
        self.directories: set[NativeIdentity] = set()
        self.entries = self.path_bytes = self.source_bytes = 0

    def snapshot(self, root: int) -> SnapshotId:
        tree = self.directory(root, (), False)
        assert tree is not None
        if (
            self.fixed_rules is not None
            and {path[:-1] for path in self.rule_digests} != self.fixed_rules.keys()
        ):
            raise _Refusal(
                "IgnoreUnsupported", (), "retained restore rule inventory changed"
            )
        raw = content.encode_snapshot(tree)
        identity = codec.object_id(raw)
        self.detached.put(identity, raw)
        return SnapshotId(identity.raw)

    def recheck(self, root: int) -> None:
        self.entries = self.path_bytes = 0
        self.ignore_budget = IgnoreBudget()
        self.directory(root, (), True)

    def _check_scope(self, info: os.stat_result, path: RawPath) -> None:
        if info.st_dev != self.device:
            raise _Refusal("UnsupportedNative", path, "crossed native volume")
        if (info.st_dev, info.st_ino) in self.protected:
            raise _Refusal("Scope", path, "path overlaps protected private storage")

    def _checked_stamp(self, fd: int, path: RawPath) -> NativeStamp:
        info = os.fstat(fd)
        self._check_scope(info, path)
        return _stamp(info)

    def _check_stamp(self, fd: int, expected: NativeStamp, path: RawPath) -> None:
        info = os.fstat(fd)
        if (
            info.st_dev != expected.device
            or info.st_ino != expected.inode
            or info.st_mode != expected.mode
            or info.st_nlink != expected.links
            or info.st_size != expected.size
            or info.st_mtime_ns != expected.modified_ns
            or info.st_ctime_ns != expected.changed_ns
        ):
            # The expected stamp was already admitted to this scan's scope.
            self._check_scope(info, path)
            raise _Refusal("Unstable", path, "native identity or attributes changed")

    def _names(self, fd: int, path: RawPath) -> tuple[bytes, ...]:
        max_name = _name_max(fd, path)
        names: set[bytes] = set()
        prefix_bytes = sum(map(len, path))
        with (
            _fd(native.open_at(fd, b".", native.DIRECTORY)) as fresh,
            os.scandir(fresh) as listing,
        ):
            for item in listing:
                name = os.fsencode(item.name)
                if not _valid_name(name, max_name) or name in names:
                    raise _Refusal(
                        "UnsupportedNative", path, "unrepresentable directory listing"
                    )
                names.add(name)
                if not path and name == self.root_metadata:
                    continue
                self.entries += 1
                self.path_bytes += prefix_bytes + len(name)
                for used, limit, unit in (
                    (len(path) + 1, self.limits.depth, "path depth"),
                    (self.entries, self.limits.entries, "directory entries"),
                    (self.path_bytes, self.limits.path_bytes, "path bytes"),
                ):
                    if used > limit:
                        raise _Refusal(
                            Code.RESOURCE_LIMIT,
                            (*path, name),
                            f"scan exceeds {limit:,} {unit} (observed {used:,}); "
                            "exclude an unneeded subtree with .yeokchamignore or use a smaller project",
                        )
        if not path and self.root_metadata is not None:
            if self.root_metadata not in names:
                raise _Refusal(
                    "Unstable", (), "verified attachment metadata disappeared"
                )
            names.remove(self.root_metadata)
        if self.use_ignore_rules:
            if self.fixed_rules is not None:
                self.omitted.update((*path, name) for name in names & _RESERVED)
            names.difference_update(_RESERVED)
        _reserved(names, path)
        return tuple(sorted(names))

    def _ignore_at(
        self, parent: int, base: RawPath, recheck: bool
    ) -> tuple[IgnoreRule, ...]:
        path = (*base, _IGNORE)
        with _operation(path), _fd(native.open_at(parent, _IGNORE, native.PIN)) as pin:
            start = self._checked_stamp(pin, path)
            if not stat.S_ISREG(start.mode) or start.links != 1 or start.size > 65536:
                raise _Refusal(
                    "IgnoreUnsupported", path, "expected bounded regular ignore file"
                )
            with _fd(native.open_at(parent, _IGNORE, native.REGULAR)) as fd:
                self._check_stamp(fd, start, path)
                data = b"".join(_feeds(fd, start.size, path))
                self._check_stamp(fd, start, path)
            with _fd(native.open_at(parent, _IGNORE, native.PIN)) as member:
                self._check_stamp(member, start, path)
        digest = hashlib.sha256(data).digest()
        if recheck and self.rule_digests[path] != digest:
            raise _Refusal("Unstable", path, "ignore rules changed")
        self.rule_digests[path] = digest
        try:
            if self.fixed_rules is not None:
                expected = self.fixed_rules.get(base)
                alternate = (
                    None
                    if self.alternate_rules is None
                    else self.alternate_rules.get(base)
                )
                if data not in (expected, alternate) and not (
                    self.discover_rules and expected is not None
                ):
                    raise _Refusal(
                        "IgnoreUnsupported", path, "retained restore rules changed"
                    )
            return parse_rules(base, data)
        except IgnoreSyntax as error:
            location = os.fsdecode(b"/".join(path))
            raise _Refusal(
                "IgnoreUnsupported", path, f"{location}:{error.line}: {error}"
            ) from error

    def directory(
        self,
        fd: int,
        path: RawPath,
        recheck: bool,
        inherited: tuple[IgnoreRule, ...] = (),
    ) -> TreeId | None:
        start = self._checked_stamp(fd, path)
        key = self.native_key(fd) if self.native_key is not None else None
        if native.casefold(fd):
            raise _Refusal("UnsupportedNative", path, "casefold directory")
        if recheck:
            _same(start, self.evidence[path].stamp, path)
            if key != self.evidence[path].key:
                raise _Refusal("Unstable", path, "native directory key changed")
        else:
            if start.identity in self.directories:
                raise _Refusal("UnsupportedNative", path, "repeated directory identity")
            self.directories.add(start.identity)
            self.evidence[path] = ObservedEntry(path, start, None, key)

        names = self._names(fd, path)
        if recheck and names != self.memberships[path]:
            raise _Refusal("Unstable", path, "directory membership changed")
        self.memberships[path] = names
        if (
            self.fixed_rules is not None
            and path in self.fixed_rules
            and _IGNORE not in names
        ):
            raise _Refusal(
                "IgnoreUnsupported",
                (*path, _IGNORE),
                "retained restore rules disappeared",
            )
        rules = inherited
        if self.use_ignore_rules and _IGNORE in names:
            rules += self._ignore_at(fd, path, recheck)
        rows: list[content.File | content.Directory] = []
        for name in names:
            if not path and name == b".git":
                continue
            child = self._entry(fd, name, path + (name,), recheck, rules)
            if (
                self.fixed_rules is not None
                and name == _IGNORE
                and not recheck
                and child is None
            ):
                raise _Refusal(
                    "IgnoreUnsupported",
                    (*path, _IGNORE),
                    "retained restore rules exclude themselves",
                )
            if child is not None:
                rows.append(child)
        self._check_stamp(fd, start, path)
        if recheck:
            return None
        raw = content.encode_tree(rows)
        identity = codec.object_id(raw)
        self.detached.put(identity, raw)
        return TreeId(identity.raw)

    def _entry(
        self,
        parent: int,
        name: bytes,
        path: RawPath,
        recheck: bool,
        rules: tuple[IgnoreRule, ...] = (),
    ) -> content.File | content.Directory | None:
        with _operation(path), _fd(native.open_at(parent, name, native.PIN)) as pin:
            start = self._checked_stamp(pin, path)
            directory_entry = stat.S_ISDIR(start.mode)
            rule = (
                winner(rules, path, directory_entry, self.ignore_budget)
                if rules
                else None
            )
            excluded = rule is not None and not rule.include
            if recheck and excluded == (path in self.evidence):
                raise _Refusal("Unstable", path, "ignore scope changed")
            if excluded:
                if self.fixed_rules is not None:
                    self.omitted.add(path)
                return None
            if recheck:
                _same(start, self.evidence[path].stamp, path)
            if (
                name == _IGNORE
                and not self.copy_ignore_bytes
                and (not stat.S_ISREG(start.mode) or start.size > 65536)
            ):
                raise _Refusal(
                    "IgnoreUnsupported", path, "expected bounded regular ignore file"
                )
            row: content.Directory | content.File | None
            if directory_entry:
                with _fd(native.open_at(pin, b".", native.DIRECTORY)) as directory:
                    self._check_stamp(directory, start, path)
                    target = self.directory(directory, path, recheck, rules)
                row = content.Directory(name, target) if target is not None else None
            else:
                row = self._leaf(parent, name, path, pin, start, recheck)
            self._check_stamp(pin, start, path)
            with _fd(native.open_at(parent, name, native.PIN)) as member:
                self._check_stamp(member, start, path)
            return row

    def _encode_file(
        self, stream: Iterable[bytes], size: int
    ) -> tuple[ContentId, tuple[tuple[StoredObjectId, int], ...]]:
        frames: dict[StoredObjectId, int] = {}

        def put(identity: StoredObjectId, raw: bytes) -> None:
            frames[identity] = len(raw)
            self.detached.put(identity, raw)

        identity = content.write_content(
            stream,
            self.detached.put if self.captured_contents is None else put,
            expected_size=size,
        )
        if size > 65536:
            self.encoded_manifests.add(identity)
        return identity, tuple(frames.items())

    def _leaf(
        self,
        parent: int,
        name: bytes,
        path: RawPath,
        pin: int,
        start: NativeStamp,
        recheck: bool,
    ) -> content.File | None:
        if not recheck:
            self.source_bytes += start.size
            if self.source_bytes > self.limits.source_bytes:
                raise _Refusal(
                    Code.RESOURCE_LIMIT,
                    path,
                    f"scan exceeds {self.limits.source_bytes:,} source bytes "
                    f"(observed {self.source_bytes:,}); exclude unneeded data with .yeokchamignore or use a smaller project",
                )

        digest = hashlib.sha256()
        cid: ContentId | None = None
        encode = not recheck and self.expected_contents is None
        cached = (
            self.known_contents.get(path)
            if encode and self.known_contents is not None and name != _IGNORE
            else None
        )
        if cached is not None and cached.size != start.size:
            cached = None
        frames: tuple[tuple[StoredObjectId, int], ...] = ()
        if stat.S_ISLNK(start.mode):
            target = os.readlink(b"", dir_fd=pin)
            if len(target) != start.size:
                raise _Refusal("Unstable", path, "symlink length changed")
            digest.update(target)
            if encode and (cached is None or digest.digest() != cached.digest):
                cid, frames = self._encode_file((target,), start.size)
            mode = content.Mode.SYMLINK
        elif stat.S_ISREG(start.mode):
            if start.links != 1:
                raise _Refusal("UnsupportedNative", path, "hardlinked regular file")
            mode = (
                content.Mode.EXECUTABLE if start.mode & 0o111 else content.Mode.REGULAR
            )
            with _fd(native.open_at(parent, name, native.REGULAR)) as fd:
                self._check_stamp(fd, start, path)

                def feeds() -> Iterator[bytes]:
                    for block in _feeds(fd, start.size, path):
                        digest.update(block)
                        yield block

                if not encode:
                    for _ in feeds():
                        pass
                elif cached is not None and start.size <= 65536:
                    data = b"".join(feeds())
                    if digest.digest() != cached.digest:
                        cid, frames = self._encode_file((data,), start.size)
                elif cached is not None:
                    for _ in feeds():
                        pass
                    first_digest = digest.digest()
                    if first_digest != cached.digest:
                        self._check_stamp(fd, start, path)
                        os.lseek(fd, 0, os.SEEK_SET)
                        digest = hashlib.sha256()
                        cid, frames = self._encode_file(feeds(), start.size)
                        if digest.digest() != first_digest:
                            raise _Refusal(
                                "Unstable", path, "source bytes changed during capture"
                            )
                else:
                    stream = feeds()
                    if name == _IGNORE and not self.copy_ignore_bytes:
                        rules = b"".join(stream)
                        if not self.use_ignore_rules and not _inert_ignore(rules):
                            raise _Refusal(
                                "IgnoreUnsupported",
                                path,
                                "only blank and comment lines supported",
                            )
                        stream = iter([rules])
                    cid, frames = self._encode_file(stream, start.size)
                self._check_stamp(fd, start, path)
        else:
            raise _Refusal("UnsupportedNative", path, "special filesystem entry")

        actual = digest.digest()
        if (
            name == _IGNORE
            and self.use_ignore_rules
            and self.rule_digests[path] != actual
        ):
            raise _Refusal("Unstable", path, "captured ignore bytes changed")
        key = self.native_key(pin) if self.native_key is not None else None
        if recheck:
            if (actual, key) != (
                self.evidence[path].byte_digest,
                self.evidence[path].key,
            ):
                raise _Refusal("Unstable", path, "source bytes or native key changed")
            return None
        self.evidence[path] = ObservedEntry(path, start, actual, key)
        if self.expected_contents is not None:
            expected = self.expected_contents.get(path)
            if expected is None or expected[1] != actual:
                raise _Refusal(Code.INTEGRITY, path, "seeded attachment bytes differ")
            cid = expected[0]
        elif cid is None:
            assert cached is not None and cached.digest == actual
            assert self.captured_contents is not None
            self.detached.reference(cached.frames)
            self.captured_contents[path] = cached
            self.reused_contents = True
            cid = cached.identity
        elif self.captured_contents is not None:
            self.captured_contents[path] = _CapturedContent(
                cid, actual, start.size, frames
            )
        assert cid is not None
        return content.File(name, mode, cid)


def observe_directory(
    root: bytes,
    *,
    limits: ObservationLimits = DEFAULT_LIMITS,
    _protected: frozenset[NativeIdentity] = frozenset(),
) -> AbstractContextManager[ObservedDirectory | ObservationRefused]:
    """Yield verified detached objects for the context's lifetime."""
    return _observe_bound(
        root, lambda: _binding(_components(root), _protected), limits, _protected
    )


@contextmanager
def _observe_bound(
    root: bytes,
    bind: _Bind,
    limits: ObservationLimits,
    protected: frozenset[NativeIdentity],
    *,
    root_metadata: bytes | None = None,
    native_key: Callable[[int], NativeKey] | None = None,
    use_ignore_rules: bool = False,
    copy_ignore_bytes: bool = False,
    fixed_rules: FixedRules | None = None,
    alternate_rules: FixedRules | None = None,
    discover_rules: bool = False,
    _verify_detached: bool = True,
    _retain_frames: bool = True,
    _expected_contents: _ExpectedContents | None = None,
    _known_contents: _CapturedContents | None = None,
) -> Iterator[ObservedDirectory | ObservationRefused]:
    if _verify_detached and not _retain_frames:
        raise ValueError("detached verification requires retained frames")
    if _expected_contents is not None and (
        _retain_frames or use_ignore_rules or not copy_ignore_bytes
    ):
        raise ValueError("expected content check needs a complete unretained scan")
    if _known_contents is not None and (_verify_detached or not _retain_frames):
        raise ValueError("reused contents require verification from the retained Store")
    attempts = 0
    with ExitStack() as spool_lifetime:
        try:
            _runtime()
            with bind() as chain:
                while True:
                    attempts += 1
                    with ExitStack() as attempt:
                        detached = (
                            attempt.enter_context(_spool(chain[0], limits))
                            if _retain_frames
                            else _Detached(None, limits)
                        )
                        started_ns, counter = time.time_ns(), time.monotonic_ns()
                        scan = _Scan(
                            detached,
                            os.fstat(chain[-1]).st_dev,
                            protected,
                            root_metadata,
                            native_key,
                            use_ignore_rules,
                            copy_ignore_bytes,
                            fixed_rules,
                            alternate_rules,
                            discover_rules,
                            _expected_contents,
                            _known_contents,
                        )
                        try:
                            with _operation(()):
                                snapshot = scan.snapshot(chain[-1])
                                if _verify_detached:
                                    content.Verifier(detached.get).verify_snapshot(
                                        snapshot
                                    )
                                scan.recheck(chain[-1])
                                _recheck_binding(chain, bind)
                                _same(
                                    _stamp(os.fstat(chain[-1])),
                                    scan.evidence[()].stamp,
                                    (),
                                )
                        except _Refusal as error:
                            if error.code != "Unstable" or attempts >= _ATTEMPTS:
                                raise
                            _recheck_binding(chain, bind)
                            continue

                        evidence = ObservationEvidence(
                            root,
                            scan.evidence[()].stamp,
                            started_ns,
                            time.time_ns(),
                            time.monotonic_ns() - counter,
                            attempts,
                            tuple(row for path, row in scan.evidence.items() if path),
                            tuple(_stamp(os.fstat(fd)).identity for fd in chain),
                            scan.evidence[()].key,
                            tuple(sorted(scan.omitted)),
                        )
                        spool_lifetime.enter_context(attempt.pop_all())
                        break
            result: ObservedDirectory | ObservationRefused = ObservedDirectory(
                snapshot,
                evidence,
                detached.get,
                tuple(detached.offsets),
                scan.captured_contents,
                scan.reused_contents,
                frozenset(scan.encoded_manifests),
            )
        except _Refusal as error:
            result = ObservationRefused(error.code, error.path, attempts, str(error))
        except ContentError as error:
            result = ObservationRefused(error.code, (), attempts, str(error))
        yield result
