"""Build and verify private restore staging directories."""

import os
import stat
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass

from . import _attachment_linux as native
from . import _observation_linux as linux
from . import codec, content
from . import observation as obs
from .attachment_control import NativeKey
from .attachment_writer import _RENAME_NOREPLACE
from .errors import Code, ContentError
from .identities import ContentId, SnapshotId, StoredObjectId, TreeId
from .object_files import ObjectFiles, StoreError, private_stat
from .restore_operation_progress import RestoreOperationId
from .restore_preview import _limits, _validate_target


@dataclass(frozen=True)
class StageEntry:
    reference: TreeId | ContentId
    mode: int
    data: bytes | None

    def row(self, name: bytes) -> content.File | content.Directory:
        if isinstance(self.reference, TreeId):
            return content.Directory(name, self.reference)
        return content.File(name, content.Mode(self.mode), self.reference)


@dataclass(frozen=True)
class StageState:
    entries: dict[obs.RawPath, StageEntry]
    children: dict[obs.RawPath, list[obs.RawPath]]


@dataclass(frozen=True)
class StageSurvey:
    snapshot: SnapshotId
    evidence: obs.ObservationEvidence


def load_state(
    snapshot: SnapshotId,
    resolve: obs.Resolver,
    *,
    target: bool = False,
    copy_ignore_bytes: bool = False,
    limits: obs.ObservationLimits = obs.DEFAULT_LIMITS,
    canonical_manifests: set[ContentId] | None = None,
) -> StageState:
    object_bytes = 0
    seen: set[StoredObjectId] = set()

    def read(identity: StoredObjectId) -> bytes | None:
        nonlocal object_bytes
        raw = resolve(identity)
        if raw is not None and identity not in seen:
            seen.add(identity)
            object_bytes += len(raw)
            if object_bytes > limits.object_bytes:
                raise ContentError(Code.RESOURCE_LIMIT, "restore object byte budget")
        return raw

    verifier = content.Verifier(
        read, limits=_limits(limits), _canonical_manifests=canonical_manifests
    )
    flat = verifier.snapshot(
        snapshot,
        max_file_bytes=limits.source_bytes if target else 0,
        max_source_bytes=limits.source_bytes,
    )
    if target and (
        defects := _validate_target(flat, verifier, copy_ignore_bytes=copy_ignore_bytes)
    ):
        path, issues = next(iter(defects.items()))
        raise ContentError(
            Code.INVALID_CONTENT, f"unsupported target at {path!r}: {issues}"
        )

    entries: dict[obs.RawPath, StageEntry] = {}
    children: dict[obs.RawPath, list[obs.RawPath]] = {}
    for path, entry in reversed(tuple(flat.items())):
        children.setdefault(path[:-1], []).append(path)
        if entry.kind == "directory":
            raw = content.encode_tree(
                entries[p].row(p[-1]) for p in children.get(path, ())
            )
            entries[path] = StageEntry(TreeId(codec.object_id(raw).raw), 3, None)
        else:
            assert entry.content is not None and entry.mode is not None
            entries[path] = StageEntry(entry.content, int(entry.mode), entry.data)
    return StageState(entries, children)


def load_copy_out_state(
    snapshot: SnapshotId,
    resolve: obs.Resolver,
    *,
    limits: obs.ObservationLimits = obs.DEFAULT_LIMITS,
    canonical_manifests: set[ContentId] | None = None,
) -> StageState:
    return load_state(
        snapshot,
        resolve,
        target=True,
        copy_ignore_bytes=True,
        limits=limits,
        canonical_manifests=canonical_manifests,
    )


@dataclass(frozen=True)
class ActionPath:
    path: obs.RawPath
    before: StageEntry | None
    after: StageEntry | None


def action_paths(
    working: StageState, target: StageState
) -> tuple[tuple[ActionPath, ...], tuple[obs.RawPath, ...]]:
    actions: list[ActionPath] = []
    affected: list[obs.RawPath] = []
    for path in sorted(working.entries.keys() | target.entries.keys()):
        if actions and path[: len(actions[-1].path)] == actions[-1].path:
            affected.append(path)
            continue
        before, after = working.entries.get(path), target.entries.get(path)
        if (
            before is not None
            and after is not None
            and before.mode == after.mode
            and (before.mode == 3 or before.reference == after.reference)
        ):
            continue
        actions.append(ActionPath(path, before, after))
        affected.append(path)
    if (
        len(affected) > obs.DEFAULT_LIMITS.entries
        or sum(sum(map(len, path)) for path in affected) > obs.DEFAULT_LIMITS.path_bytes
    ):
        raise ContentError(Code.RESOURCE_LIMIT, "restore affected path budget")
    return tuple(actions), tuple(affected)


def _slot(ordinal: int) -> bytes:
    # a single raw leaf under the generation directory
    return str(ordinal).encode("ascii")


def stage_snapshot(actions: tuple[ActionPath, ...]) -> SnapshotId:
    return stage_objects(actions)[0]


def stage_objects(
    actions: tuple[ActionPath, ...],
) -> tuple[SnapshotId, dict[StoredObjectId, bytes]]:
    raw = content.encode_tree(
        action.after.row(_slot(ordinal))
        for ordinal, action in enumerate(actions)
        if action.after is not None
    )
    tree = TreeId(codec.object_id(raw).raw)
    wire = content.encode_snapshot(tree)
    snapshot = SnapshotId(codec.object_id(wire).raw)
    return snapshot, {StoredObjectId(tree.raw): raw, StoredObjectId(snapshot.raw): wire}


def check_stage_capacity(
    actions: tuple[ActionPath, ...], resolve: obs.Resolver
) -> None:
    """Keep the private stage bounded when the surrounding Space is larger."""
    both = actions + tuple(ActionPath(item.path, None, item.before) for item in actions)
    state, objects = stage_objects(both)
    load_state(state, lambda identity: objects.get(identity) or resolve(identity))


_EXCLUSIVE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


def _write_entry(
    parent: int, name: bytes, source: StageState, path: obs.RawPath
) -> None:
    entry = source.entries[path]
    if entry.mode == 3:
        os.mkdir(name, 0o700, dir_fd=parent)
        with obs._fd(linux.open_at(parent, name, linux.DIRECTORY)) as fd:
            private_stat(fd, directory=True)
            for child in source.children.get(path, ()):
                _write_entry(fd, child[-1], source, child)
            os.fsync(fd)
        return
    assert entry.data is not None
    if entry.mode == content.Mode.SYMLINK:
        os.symlink(entry.data, name, dir_fd=parent)
        return
    with obs._fd(os.open(name, _EXCLUSIVE, 0o600, dir_fd=parent)) as fd:
        body = memoryview(entry.data)
        while body:
            written = os.write(fd, body)
            if not written:
                raise OSError("staged file write made no progress")
            body = body[written:]
        os.fchmod(fd, 0o700 if entry.mode == content.Mode.EXECUTABLE else 0o600)
        os.fsync(fd)


def surveyed(
    result: obs.ObservedDirectory | obs.ObservationRefused,
) -> obs.ObservedDirectory:
    if isinstance(result, obs.ObservationRefused):
        if isinstance(result.code, Code):
            raise ContentError(result.code, result.detail)
        raise StoreError(
            "RecoveryRequired", f"restore survey {result.code}: {result.detail}"
        )
    return result


def _check_stage_permissions(evidence: obs.ObservationEvidence) -> None:
    for entry in evidence.entries:
        mode = entry.stamp.mode
        if stat.S_ISLNK(mode):
            continue
        expected_mode = 0o700 if stat.S_ISDIR(mode) or mode & 0o111 else 0o600
        if stat.S_IMODE(mode) != expected_mode:
            raise ContentError(
                Code.INTEGRITY, f"staged permissions changed at {entry.path!r}"
            )


def _sync_stage_tree(
    fd: int, evidence: obs.ObservationEvidence, key: Callable[[int], NativeKey]
) -> None:
    children: dict[obs.RawPath, list[obs.ObservedEntry]] = {}
    for entry in evidence.entries:
        children.setdefault(entry.path[:-1], []).append(entry)

    def check(fd: int, entry: obs.ObservedEntry) -> None:
        obs._same(obs._stamp(os.fstat(fd)), entry.stamp, entry.path)
        if key(fd) != entry.key:
            raise StoreError(
                "RecoveryRequired", "staged entry identity changed during sync"
            )

    def sync_directory(fd: int, path: obs.RawPath) -> None:
        for entry in children.get(path, ()):
            mode = entry.stamp.mode
            flags = (
                linux.DIRECTORY
                if stat.S_ISDIR(mode)
                else linux.REGULAR
                if stat.S_ISREG(mode)
                else linux.PIN
            )
            with obs._fd(linux.open_at(fd, entry.path[-1], flags)) as child:
                check(child, entry)
                if stat.S_ISDIR(mode):
                    sync_directory(child, entry.path)
                elif stat.S_ISREG(mode):
                    os.fsync(child)
                check(child, entry)
        os.fsync(fd)

    obs._same(obs._stamp(os.fstat(fd)), evidence.root, ())
    sync_directory(fd, ())
    obs._same(obs._stamp(os.fstat(fd)), evidence.root, ())


class PrivateStage:
    """Access or publish only the exact private stage belonging to one operation."""

    def __init__(
        self, files: ObjectFiles, operation: RestoreOperationId, root: NativeKey
    ):
        self.files = files
        self.operation = operation
        self.root = root

    @staticmethod
    def candidate(nonce: bytes) -> bytes:
        return b"candidate-" + nonce.hex().encode("ascii")

    def _key(self, fd: int) -> NativeKey:
        try:
            key = native._key(fd, self.root.boot, allow_symlink=True)
        except native._Mismatch as error:
            raise StoreError(
                "RecoveryRequired", "cannot verify private stage native identity"
            ) from error
        if key.scope != self.root.scope:
            raise StoreError(
                "RecoveryRequired", "private stage and Space use different native scope"
            )
        return key

    @contextmanager
    def _owner(self, *, create: bool = False) -> Iterator[int]:
        if native.boot_id() != self.root.boot:
            raise StoreError("RecoveryRequired", "stage boot changed")
        self.files.check_binding()
        with ExitStack() as stack:
            parent = self.files.root
            self._key(parent)
            for name in (b"staging", b"restore", self.operation.hex().encode("ascii")):
                if create:
                    try:
                        os.mkdir(name, 0o700, dir_fd=parent)
                    except FileExistsError:
                        pass
                fd = stack.enter_context(
                    obs._fd(linux.open_at(parent, name, linux.DIRECTORY))
                )
                private_stat(fd, directory=True)
                self._key(fd)
                if create:
                    os.fsync(parent)
                parent = fd
            yield parent

    @contextmanager
    def _generation(
        self, parent: int, leaf: bytes, expected: NativeKey
    ) -> Iterator[int]:
        with obs._fd(linux.open_at(parent, leaf, linux.DIRECTORY)) as fd:
            private_stat(fd, directory=True)
            if self._key(fd) != expected:
                raise StoreError(
                    "RecoveryRequired", "private restore stage identity changed"
                )
            yield fd

    def build(
        self,
        nonce: bytes,
        target: StageState,
        actions: tuple[ActionPath, ...],
        *,
        generation: int = 0,
    ) -> NativeKey:
        leaf = self.candidate(nonce)
        with self._owner(create=True) as parent:
            if native._present(parent, str(generation).encode("ascii")):
                raise StoreError(
                    "RecoveryRequired", "unowned restore generation already present"
                )
            os.mkdir(leaf, 0o700, dir_fd=parent)
            with obs._fd(linux.open_at(parent, leaf, linux.DIRECTORY)) as fd:
                private_stat(fd, directory=True)
                for ordinal, action in enumerate(actions):
                    if action.after is not None:
                        _write_entry(fd, _slot(ordinal), target, action.path)
                os.fsync(fd)
                os.fsync(parent)
                return self._key(fd)

    @contextmanager
    def observe(
        self,
        leaf: bytes,
        expected: NativeKey,
        *,
        copy_ignore_bytes: bool = False,
    ) -> Iterator[obs.ObservedDirectory]:
        @contextmanager
        def bind() -> Iterator[tuple[int, ...]]:
            with (
                obs._fd(os.open(b"/", linux.DIRECTORY)) as system,
                self._owner() as parent,
                self._generation(parent, leaf, expected) as generation,
            ):
                yield system, parent, generation

        with obs._observe_bound(
            b"private restore stage",
            bind,
            obs.DEFAULT_LIMITS,
            frozenset(),
            native_key=self._key,
            copy_ignore_bytes=copy_ignore_bytes,
        ) as result:
            yield surveyed(result)

    def survey(self, leaf: bytes, expected: NativeKey) -> StageSurvey:
        with self.observe(leaf, expected) as verified:
            _check_stage_permissions(verified.evidence)
            return StageSurvey(verified.snapshot, verified.evidence)

    def locate(self, nonce: bytes, *, generation: int = 0) -> bytes:
        candidate = self.candidate(nonce)
        numbered = str(generation).encode("ascii")
        with self._owner() as parent:
            pending = native._present(parent, candidate)
            published = native._present(parent, numbered)
        if pending == published:
            raise StoreError(
                "RecoveryRequired", "restore stage has ambiguous or missing placement"
            )
        return candidate if pending else numbered

    def sync(self, leaf: bytes, expected: NativeKey, surveyed: StageSurvey) -> None:
        try:
            with (
                self._owner() as parent,
                self._generation(parent, leaf, expected) as fd,
            ):
                _sync_stage_tree(fd, surveyed.evidence, self._key)
                os.fsync(parent)
        except obs._Refusal as error:
            raise StoreError(
                "RecoveryRequired", "staged evidence changed during sync"
            ) from error

    def publish(self, leaf: bytes, expected: NativeKey, *, generation: int = 0) -> None:
        numbered = str(generation).encode("ascii")
        with self._owner() as parent, self._generation(parent, leaf, expected):
            if leaf != numbered:
                linux._checked(
                    linux._LIBC.renameat2(
                        parent, leaf, parent, numbered, _RENAME_NOREPLACE
                    )
                )
            os.fsync(parent)
