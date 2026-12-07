"""Resolve everyday CLI operations against a verified native attachment."""

import hashlib
import os
import secrets
import sqlite3
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import _attachment_linux as native
from . import _observation_darwin as apfs
from . import _observation_linux as btrfs
from . import codec
from ._native_rename import rename_noreplace
from .attachment_control import AttachmentToken
from .attachment_reader import AttachmentEvidence, RecordedPhase
from .attachment_writer import _native_errors
from .authority_bundle import EpochId
from .errors import Code, ContentError
from .governed_workflow_store import GovernedWorkflowReader, GovernedWorkflowStore
from .identities import RecordId, RepositoryId, SnapshotId, StoredObjectId, WorkspaceId
from .managed_rebind import _capture_binding
from .object_files import StoreError, check_runtime, checked_path, private_stat
from .observation import _binding, _components, _fd, _stamp, native_path, native_root
from .publication_reference import PublicationReference
from .save_reference import SaveReference, verify_reference

if TYPE_CHECKING:
    from .transfer_progress import TransferProgress

type InspectionView = Callable[[], AbstractContextManager[sqlite3.Connection]]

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
    if sys.platform == "darwin":
        base = Path(xdg) if xdg else Path(os.fsdecode(apfs.root_path())) / "state"
        return checked_path(base / "yeokcham-v2")
    base = (
        Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local/state"
    )
    return checked_path(base / "yeokcham-v2")


def _private_directory(path: Path) -> None:
    checked_path(path)
    if sys.platform == "darwin":
        check_runtime(path)
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    with _fd(os.open(path, _DIRECTORY)) as fd:
        private_stat(fd, directory=True)
    # Persist each new ancestor before exposing a dependent attachment.
    for parent in path.parents:
        with _fd(os.open(parent, _DIRECTORY)) as fd:
            os.fsync(fd)
        if os.fsencode(parent) == native_root():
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
    with open_context(start, allow_recovery=allow_recovery) as (context, _):
        return context


@contextmanager
def open_context(
    start: Path, *, allow_recovery: bool = False
) -> Iterator[tuple[Context, GovernedWorkflowReader]]:
    with _open_binding(start) as (context, reader, marker):
        evidence = reader.inspect_capture_attachment(context.space)
        _verify(reader, context, marker, allow_recovery, evidence)
        yield context, reader


@contextmanager
def open_inspection(
    start: Path, *, allow_recovery: bool = False
) -> Iterator[tuple[Context, GovernedWorkflowReader, InspectionView]]:
    """Check ownership and supply its image for the first inspection read."""
    with _open_binding(start) as (context, reader, marker), ExitStack() as lease:
        metadata = reader._metadata
        lease.enter_context(metadata._reader())
        db = lease.enter_context(metadata._connection())
        evidence = _capture_binding(db, metadata._claim_evidence(db, context.space))
        _verify(reader, context, marker, allow_recovery, evidence)

        @contextmanager
        def view() -> Iterator[sqlite3.Connection]:
            try:
                yield db
            finally:
                # A live scan must release the metadata lease before reading files.
                lease.close()

        yield context, reader, view


@contextmanager
def _open_binding(
    start: Path,
) -> Iterator[tuple[Context, GovernedWorkflowReader, bytes]]:
    start = start.resolve(strict=True)
    if sys.platform == "darwin":
        check_runtime(start)
    for root in (start, *start.parents):
        if sys.platform == "darwin" and os.fsencode(root) == native_root():
            break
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
        _require_store(context)
        with GovernedWorkflowReader.open(context.store, context.repository) as reader:
            yield context, reader, raw
            return
    raise ContentError(
        Code.UNAVAILABLE, "run init in the directory you want Yeokcham to Save"
    )


def _verify(
    reader: GovernedWorkflowReader,
    context: Context,
    marker: bytes,
    allow_recovery: bool,
    evidence: AttachmentEvidence | None,
) -> None:
    if (
        evidence is None
        or evidence.phase is not RecordedPhase.ACTIVATION
        or evidence.seal is None
        or evidence.seal.marker != marker
        or native_path((*evidence.claim.parent.components, evidence.claim.leaf))
        != os.fsencode(context.root)
    ):
        raise StoreError("InvalidStore", "the Store does not own this directory")
    placement = native.inspect(
        evidence.claim, evidence.seal, reader._metadata._protected_directories()
    )
    if placement is not native.Placement.DESTINATION and (
        not allow_recovery or placement is not native.Placement.RECOVERY_REQUIRED
    ):
        guidance = (
            "The APFS pilot needs the original workspace in the same mount and boot session."
            if sys.platform == "darwin"
            else "Start with status and rebind-status"
        )
        raise StoreError(
            "RecoveryRequired",
            f"workspace placement is {placement}. {guidance}",
        )


def _require_store(context: Context) -> None:
    if not context.store.is_dir():
        raise ContentError(
            Code.UNAVAILABLE,
            "repository is unavailable in XDG_STATE_HOME",
        )
    with _fd(os.open(state_root(), _DIRECTORY)) as state:
        private_stat(state, directory=True)


def for_save(reference: SaveReference) -> Context:
    context = Context(Path.cwd(), reference.repository, reference.capture.workspace)
    _require_store(context)
    with GovernedWorkflowReader.open(context.store, context.repository) as reader:
        verify_reference(reader, reference)
    return context


def for_publication(reference: PublicationReference) -> Context:
    context = Context(Path.cwd(), reference.repository, reference.space)
    _require_store(context)
    return context


def _publish_locator(directory: int, name: bytes, value: bytes) -> None:
    if sys.platform == "darwin":
        temporary = b".locator-" + secrets.token_hex(16).encode("ascii")
        with _fd(
            os.open(
                temporary,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC,
                0o600,
                dir_fd=directory,
            )
        ) as fd:
            try:
                if os.write(fd, value) != len(value):
                    raise OSError("short workspace locator write")
                os.fsync(fd)
                rename_noreplace(directory, temporary, directory, name)
            except FileExistsError:
                pass
            finally:
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass
        return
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


def _reserve_root(
    root: Path, repository: RepositoryId | None = None
) -> tuple[Context, AttachmentToken]:
    locators = state_root() / "workspaces"
    _private_directory(locators.parent)
    _private_directory(locators)
    name = hashlib.sha256(os.fsencode(root)).hexdigest().encode("ascii")
    with _fd(os.open(locators, _DIRECTORY)) as directory:
        try:
            raw = _read_small(directory, name, private=True)
        except FileNotFoundError:
            if root.exists() and _marker(root) is not None:
                raise StoreError(
                    "DestinationExists", "use status for this attached directory"
                )
            _publish_locator(
                directory,
                name,
                codec.encode(
                    [
                        1,
                        secrets.token_bytes(32)
                        if repository is None
                        else repository.raw,
                        secrets.token_bytes(16),
                        secrets.token_bytes(16),
                    ]
                ),
            )
            raw = _read_small(directory, name, private=True)
        os.fsync(directory)
    version, identity, space, token = _record(raw, 4)
    if version != 1 or not all(
        isinstance(part, bytes) for part in (identity, space, token)
    ):
        raise StoreError("InvalidStore", "invalid initialization locator")
    assert isinstance(identity, bytes)
    assert isinstance(space, bytes)
    assert isinstance(token, bytes)
    context = Context(root, RepositoryId(identity), WorkspaceId(space))
    if repository is not None and context.repository != repository:
        raise StoreError("RequestMismatch", "directory reserved for another repository")
    return context, AttachmentToken(token)


def _initialize_store(context: Context) -> None:
    from tempfile import TemporaryDirectory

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
                rename_noreplace(source, b"store", destination, b"store")
            except FileExistsError:
                pass
            os.fsync(destination)
            os.fsync(source)


def _project_root(root: Path) -> None:
    state = state_root()
    with _native_errors():
        _components(os.fsencode(root))
        _components(os.fsencode(root.parent))
        _components(os.fsencode(state))
    if sys.platform == "darwin":
        check_runtime(state)
    if root.parent in state.parents or state in (root, *root.parents):
        raise ContentError(
            Code.INVALID_CONTENT,
            "Keep the workspace parent separate from XDG_STATE_HOME. "
            "Use sibling directories such as checkouts/ and state/.",
        )
    with _fd(os.open(root.parent, _DIRECTORY)) as parent:
        try:
            private_stat(parent, directory=True)
        except StoreError as error:
            raise StoreError(
                "InvalidStore",
                "the project parent must be owned by you and have mode 0700",
            ) from error


def doctor(path: Path) -> dict[str, object]:
    from .managed_service import check_worker_runtime
    from .signing_provider import _sodium

    root = path.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("doctor requires an existing project directory")
    check_runtime(root)
    _project_root(root)
    state = state_root()
    existing = next(parent for parent in (state, *state.parents) if parent.exists())
    if state.exists():
        with _fd(os.open(state, _DIRECTORY)) as directory:
            private_stat(directory, directory=True)
    warnings = []
    if sys.platform == "darwin":
        warnings.append("Experimental APFS profile. Automatic Saves are unavailable.")
    else:
        with _native_errors():
            state_parts = (
                () if existing == Path("/home") else _components(os.fsencode(existing))
            )
            with (
                _binding(_components(os.fsencode(root.parent)), frozenset()) as parent,
                _fd(
                    btrfs.open_at(parent[-1], os.fsencode(root.name), _DIRECTORY)
                ) as project,
                _binding(state_parts, frozenset()),
                _fd(os.open("/tmp", _DIRECTORY)) as temporary,
            ):
                if os.fstat(project).st_dev != os.fstat(parent[-1]).st_dev:
                    raise StoreError(
                        "UnsupportedRuntime", "workspace crosses a Btrfs subvolume"
                    )
                if btrfs.filesystem(temporary) != btrfs.TMPFS:
                    raise StoreError("UnsupportedRuntime", "mount tmpfs at /tmp")
        for check in (check_worker_runtime, _sodium):
            try:
                check()
            except (StoreError, ContentError) as error:
                warnings.append(str(error).removeprefix(f"{error.code}: "))
    return {
        "status": "RuntimeReady",
        "path": str(root),
        "state_path": str(state),
        "warnings": warnings,
    }


def initialize(path: Path) -> tuple[Context, dict[str, object]]:
    root = path.resolve(strict=True)
    if not root.is_dir():
        raise ContentError(Code.INVALID_CONTENT, "init requires an existing directory")
    _project_root(root)
    check_runtime(root)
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
        if sys.platform != "darwin":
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


def continue_save(
    path: Path,
    source: SaveReference,
    key: bytes,
    *,
    carried: tuple[SnapshotId, dict[StoredObjectId, bytes]] | None = None,
    progress: Callable[[str], None] | None = None,
) -> tuple[Context, dict[str, object]]:
    for_save(source)
    context, token, staging = _checkout(path, source.repository)
    root = context.root
    with GovernedWorkflowStore.open(context.store, context.repository) as store:
        receipt = store.attach_save(
            context.space,
            source,
            parent=root.parent,
            staging=staging,
            leaf=os.fsencode(root.name),
            key=key,
            token=token,
            carried=carried,
            progress=progress,
        )
        store.enroll_rebind(context.space)
        store.register_managed(context.space)
    return context, {
        "status": "Attached" if carried is None else "Carried",
        "path": str(root),
        "space": context.space.hex(),
        "save": int(carried is not None and carried[0] != source.state),
        "state": (source.state if carried is None else carried[0]).hex(),
        "claim": receipt.claim.hex(),
    }


def checkout_accepted(
    path: Path, origin: Context, record: RecordId
) -> tuple[Context, dict[str, object]]:
    context, token, staging = _checkout(path, origin.repository)
    root = context.root
    with GovernedWorkflowStore.open(context.store, context.repository) as store:
        receipt = store.attach_checkout(
            context.space,
            record,
            parent=root.parent,
            staging=staging,
            leaf=os.fsencode(root.name),
            key=b"yeokcham/cli/checkout/v1",
            token=token,
        )
        store.enroll_rebind(context.space)
        store.register_managed(context.space)
    with GovernedWorkflowReader.open(context.store, context.repository) as reader:
        initial = reader.history(context.space, limit=1)[0]
    return context, {
        "status": "CheckedOut",
        "path": str(root),
        "space": context.space.hex(),
        "record": record.hex(),
        "save": 0,
        "state": initial.snapshot.hex(),
        "claim": receipt.claim.hex(),
    }


def _checkout(
    path: Path, repository: RepositoryId
) -> tuple[Context, AttachmentToken, Path]:
    if path.name in ("", ".."):
        raise ValueError("give an absent destination below an existing parent")
    root = path.parent.resolve(strict=True) / path.name
    if root.is_symlink() or (
        root.exists() and (not root.is_dir() or _marker(root) is None)
    ):
        raise StoreError("DestinationExists", "choose an absent destination directory")
    _project_root(root)
    context, token = _reserve_root(root, repository)
    staging = context.store.parent / "stage"
    _private_directory(staging)
    return context, token, staging


def clone(
    path: Path,
    source: str,
    *,
    repository: RepositoryId,
    record: RecordId,
    authority: bytes,
    epoch: EpochId,
    policy: RecordId,
    ca_file: Path | None,
    key: bytes,
    progress: "TransferProgress | None" = None,
) -> tuple[Context, dict[str, object]]:
    from .reference_incremental_io import open_incremental

    if progress is not None:
        progress.phase("Preparing checkout.")
    context, token, staging = _checkout(path, repository)
    if not context.store.exists():
        _initialize_store(context)
    root = context.root
    with GovernedWorkflowStore.open(context.store, context.repository) as store:
        if progress is not None:
            progress.phase("Reading and verifying the signed invitation.")
        with open_incremental(source, ca_file=ca_file) as (header, fetch):
            store.receive_incremental(
                header,
                fetch,
                root=authority,
                record=record,
                epoch=epoch,
                policy=policy,
                on_object=None if progress is None else progress.object_verified,
            )
        if progress is not None:
            progress.objects()
            progress.phase("Writing checkout and registering Save #0.")
        receipt = store.attach_checkout(
            context.space,
            record,
            parent=root.parent,
            staging=staging,
            leaf=os.fsencode(root.name),
            key=key,
            token=token,
        )
        store.enroll_rebind(context.space)
        store.register_managed(context.space)
    with GovernedWorkflowReader.open(context.store, context.repository) as reader:
        initial = reader.history(context.space, limit=1)[0]
    return context, {
        "status": "Cloned",
        "path": str(root),
        "space": context.space.hex(),
        "record": record.hex(),
        "save": 0,
        "state": initial.snapshot.hex(),
        "claim": receipt.claim.hex(),
    }
