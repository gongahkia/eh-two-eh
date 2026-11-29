"""Resolve everyday CLI operations against a verified native attachment."""

import hashlib
import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from . import _attachment_linux as native
from . import _observation_linux as linux
from . import codec
from .attachment_control import AttachmentToken
from .attachment_reader import RecordedPhase
from .attachment_writer import _RENAME_NOREPLACE, _native_errors
from .errors import Code, ContentError
from .governed_workflow_store import GovernedWorkflowReader, GovernedWorkflowStore
from .identities import RepositoryId, WorkspaceId
from .object_files import StoreError, checked_path, private_stat
from .observation import _components, _fd, _stamp

PROFILE = "governed-workflow"
_DIRECTORY = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
_READ = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC
_LIMIT = 256


@dataclass(frozen=True)
class Context:
    root: Path
    repository: RepositoryId
    space: WorkspaceId

    @property
    def store(self) -> Path:
        return state_root() / "repositories" / self.repository.hex() / "store"


def state_root() -> Path:
    xdg = os.environ.get("XDG_STATE_HOME")
    base = (
        Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local/state"
    )
    return checked_path(base / "yeokcham-v2")


def _private_directory(path: Path) -> None:
    checked_path(path)
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    with _fd(os.open(path, _DIRECTORY)) as fd:
        private_stat(fd, directory=True)
    # Persist each new ancestor before exposing a dependent attachment.
    for parent in path.parents:
        with _fd(os.open(parent, _DIRECTORY)) as fd:
            os.fsync(fd)
        if parent == Path("/home"):
            break


def _read_small(directory: int, name: bytes, *, private: bool = False) -> bytes:
    with _fd(os.open(name, _READ, dir_fd=directory)) as fd:
        if private:
            private_stat(fd, directory=False)
        before = _stamp(os.fstat(fd))
        if (
            not stat.S_ISREG(before.mode)
            or before.links != 1
            or not 0 < before.size <= _LIMIT
        ):
            raise StoreError("InvalidStore", "invalid attachment or locator file")
        raw = os.read(fd, _LIMIT + 1)
        if (
            len(raw) != before.size
            or _stamp(os.fstat(fd)) != before
            or _stamp(os.stat(name, dir_fd=directory, follow_symlinks=False)) != before
        ):
            raise StoreError("InvalidStore", "attachment or locator changed")
        return raw


def _record(raw: bytes, length: int) -> list[codec.Value]:
    value = codec.decode(raw, max_bytes=_LIMIT, max_items=12, max_depth=2)
    if (
        not isinstance(value, list)
        or len(value) != length
        or codec.encode(value) != raw
    ):
        raise StoreError("InvalidStore", "invalid attachment or locator format")
    return value


def _marker(root: Path) -> bytes | None:
    with _fd(os.open(root, _DIRECTORY)) as work:
        try:
            marker = os.open(native._META, _DIRECTORY, dir_fd=work)
        except FileNotFoundError:
            return None
        with _fd(marker) as fd:
            return _read_small(fd, native._MARKER)


def discover(start: Path, *, allow_recovery: bool = False) -> Context:
    start = start.resolve(strict=True)
    for root in (start, *start.parents):
        raw = _marker(root)
        if raw is None:
            continue
        prefix, version, repository, space, _, _ = _record(raw, 6)
        if (
            (prefix, version) != (10, 2)
            or not isinstance(repository, bytes)
            or not isinstance(space, bytes)
        ):
            raise StoreError("InvalidStore", "invalid attachment marker")
        context = Context(root, RepositoryId(repository), WorkspaceId(space))
        _verify(context, raw, allow_recovery)
        return context
    raise ContentError(
        Code.UNAVAILABLE, "run init in the directory you want Yeokcham to Save"
    )


def _verify(context: Context, marker: bytes, allow_recovery: bool) -> None:
    if not context.store.is_dir():
        raise ContentError(
            Code.UNAVAILABLE,
            "open this Space with its explicit --store and --repository",
        )
    with _fd(os.open(state_root(), _DIRECTORY)) as state:
        private_stat(state, directory=True)
    with GovernedWorkflowReader.open(context.store, context.repository) as reader:
        evidence = reader.inspect_capture_attachment(context.space)
        if (
            evidence is None
            or evidence.phase is not RecordedPhase.ACTIVATION
            or evidence.seal is None
            or evidence.seal.marker != marker
            or b"/home/"
            + b"/".join((*evidence.claim.parent.components, evidence.claim.leaf))
            != os.fsencode(context.root)
        ):
            raise StoreError("InvalidStore", "the Store does not own this directory")
        placement = native.inspect(
            evidence.claim, evidence.seal, reader._metadata._protected_directories()
        )
        if placement is not native.Placement.DESTINATION and (
            not allow_recovery or placement is not native.Placement.RECOVERY_REQUIRED
        ):
            raise StoreError(
                "RecoveryRequired",
                f"workspace placement is {placement}. Start with status and rebind-status",
            )


def _publish_locator(directory: int, name: bytes, value: bytes) -> None:
    with _fd(
        os.open(
            b".", os.O_TMPFILE | os.O_WRONLY | os.O_CLOEXEC, 0o600, dir_fd=directory
        )
    ) as fd:
        if os.write(fd, value) != len(value):
            raise OSError("short workspace locator write")
        os.fsync(fd)
        try:
            os.link(
                f"/proc/self/fd/{fd}", name, dst_dir_fd=directory, follow_symlinks=True
            )
        except FileExistsError:
            pass


def _reserve_root(root: Path) -> tuple[Context, AttachmentToken]:
    locators = state_root() / "workspaces"
    _private_directory(locators.parent)
    _private_directory(locators)
    name = hashlib.sha256(os.fsencode(root)).hexdigest().encode("ascii")
    with _fd(os.open(locators, _DIRECTORY)) as directory:
        try:
            raw = _read_small(directory, name, private=True)
        except FileNotFoundError:
            if _marker(root) is not None:
                raise StoreError(
                    "DestinationExists", "use status for this attached directory"
                )
            _publish_locator(
                directory,
                name,
                codec.encode(
                    [
                        1,
                        secrets.token_bytes(32),
                        secrets.token_bytes(16),
                        secrets.token_bytes(16),
                    ]
                ),
            )
            raw = _read_small(directory, name, private=True)
        os.fsync(directory)
    version, repository, space, token = _record(raw, 4)
    if version != 1 or not all(
        isinstance(part, bytes) for part in (repository, space, token)
    ):
        raise StoreError("InvalidStore", "invalid initialization locator")
    assert isinstance(repository, bytes)
    assert isinstance(space, bytes)
    assert isinstance(token, bytes)
    return Context(root, RepositoryId(repository), WorkspaceId(space)), AttachmentToken(
        token
    )


def _initialize_store(context: Context) -> None:
    parent = context.store.parent
    with TemporaryDirectory(prefix="initializing-", dir=parent) as scratch:
        pending = Path(scratch) / "store"
        with GovernedWorkflowStore.initialize(pending, context.repository):
            pass
        with (
            _fd(os.open(scratch, _DIRECTORY)) as source,
            _fd(os.open(parent, _DIRECTORY)) as destination,
        ):
            try:
                linux._checked(
                    linux._LIBC.renameat2(
                        source, b"store", destination, b"store", _RENAME_NOREPLACE
                    )
                )
            except FileExistsError:
                pass
            os.fsync(destination)
            os.fsync(source)


def initialize(path: Path) -> tuple[Context, dict[str, object]]:
    root = path.resolve(strict=True)
    state = state_root()
    with _native_errors():
        _components(os.fsencode(root))
        _components(os.fsencode(root.parent))
        _components(os.fsencode(state))
    if not root.is_dir():
        raise ContentError(Code.INVALID_CONTENT, "init requires an existing directory")
    if root.parent in state.parents or state in (root, *root.parents):
        raise ContentError(
            Code.INVALID_CONTENT,
            "keep the workspace parent separate from XDG_STATE_HOME",
        )
    with _fd(os.open(root.parent, _DIRECTORY)) as parent:
        try:
            private_stat(parent, directory=True)
        except StoreError as error:
            raise StoreError(
                "InvalidStore",
                "init requires an owner-only parent directory (mode 0700)",
            ) from error
    context, token = _reserve_root(root)
    staging = context.store.parent / "stage"
    _private_directory(staging)
    if not context.store.exists():
        _initialize_store(context)
    with GovernedWorkflowStore.open(context.store, context.repository) as store:
        store.register_workspace(context.space)
        receipt = store.adopt(
            context.space,
            parent=root.parent,
            staging=staging,
            leaf=os.fsencode(root.name),
            key=b"yeokcham/cli/init/v1",
            token=token,
        )
        store.register_managed(context.space)
    with GovernedWorkflowReader.open(context.store, context.repository) as reader:
        initial = reader.history(context.space, limit=1)[0]
    return context, {
        "status": "Initialized",
        "path": str(root),
        "space": context.space.hex(),
        "save": initial.identity.sequence,
        "state": initial.snapshot.hex(),
        "claim": receipt.claim.hex(),
    }
