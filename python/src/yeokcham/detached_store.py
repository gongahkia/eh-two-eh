"""Fresh private metadata with pending Save ownership and diagnostic drafts."""

import hashlib
import os
import sqlite3
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from types import TracebackType
from typing import Literal, Self

from . import codec, content, detached_schema
from .errors import Code, ContentError
from .identities import (
    CaptureId,
    ContentId,
    RepositoryId,
    SnapshotId,
    StoredObjectId,
    WorkspaceId,
)
from .object_files import (
    ObjectFiles,
    StorageCode,
    StoreError,
    check_runtime,
    checked_path,
    io_error,
    private_stat,
)
from .private_schema import APPLICATION_ID, schema_rows
from .private_store import (
    MAX_SEQUENCE,
    Capture,
    CaptureResult,
    Resolver,
    _arguments,
    _errors,
    _key,
    _rollback_after_error,
    _workspace_id,
)
from .retained_roots import RECLAMATION_PROFILES

MARKER = b"YEOKCHAM-PY-PRIVATE\n2\ndetached-pending-v1\n"
DB = "metadata.sqlite3"
DRAFT_DOMAIN = b"yeokcham/restore-draft/v1\0"
Phase = Literal["pending", "completed"]
Closure = Literal["verified", "missing", "invalid", "unverified"]
Write = Literal[
    "workspace",
    "pending",
    "completion",
    "draft",
    "close-draft",
    "attachment-claim",
    "attachment-seal",
    "restore-plan",
    "copy-out-plan",
    "copy-out-stage-attempt",
    "copy-out-stage",
    "copy-out-prepared",
    "copy-out-applying",
    "copy-out-publication",
    "copy-out-publication-pause",
    "copy-out-materialized",
    "copy-out-materialization-pause",
    "copy-out-result",
    "copy-out-result-pause",
    "copy-out-completed",
    "copy-out-completion-pause",
    "copy-out-cleanup",
    "copy-out-recovery-intent",
    "copy-out-recovery-confirmation",
    "copy-out-recovered",
    "managed-registration",
    "managed-preference",
    "managed-attempt",
    "managed-observation",
    "rebind-enrollment",
    "rebind-plan",
    "rebind-activation",
    "restore-operation",
    "restore-retention",
    "restore-stage",
    "restore-prepared",
    "restore-applying",
    "restore-action",
    "restore-materialized",
    "restore-commit",
    "restore-complete",
    "restore-cancel",
    "restore-recovery-draft",
    "restore-recovery",
    "restore-safety-draft",
    "restore-safety-ready",
    "restore-safety-attempt",
    "restore-safety-action",
    "restore-safety-materialized",
    "restore-safety-switch",
    "restore-safety-done",
    "restore-keep-current",
    "restore-keep-switch",
    "restore-keep-done",
    "workflow-authority",
    "workflow-bootstrap",
    "workflow-history",
    "workflow-reconcile",
    "workflow-checkout",
    "workflow-seed",
    "team-init",
    "team-membership",
    "team-membership-receipt",
    "workflow-reserve",
    "workflow-publish",
    "workflow-receive",
    "workflow-accept",
    "workflow-compose",
    "archive-prepare",
    "archive-upload",
    "archive-complete",
    "archive-track",
    "archive-retire",
    "archive-install",
    "workflow-policy",
    "workflow-review",
]


@dataclass(frozen=True)
class SpaceState:
    workspace: WorkspaceId
    version: int
    cursor: CaptureId | None
    next_sequence: int | None

    def __post_init__(self) -> None:
        _workspace_id(self.workspace)
        if type(self.version) is not int or not 0 <= self.version <= MAX_SEQUENCE:
            raise ValueError("invalid Space version")
        if self.next_sequence is not None and (
            type(self.next_sequence) is not int
            or not 0 <= self.next_sequence < MAX_SEQUENCE
        ):
            raise ValueError("invalid Space allocator")
        if self.cursor is not None and (
            type(self.cursor) is not CaptureId
            or self.cursor.workspace != self.workspace
        ):
            raise TypeError("cursor belongs to this Space")


@dataclass(frozen=True)
class SaveRequest:
    state: Phase
    digest: bytes
    snapshot: SnapshotId
    expected_version: int
    parent: CaptureId | None
    result: CaptureResult | None
    eligible: bool | None
    closure: Closure = "unverified"
    error: Code | StorageCode | None = None


@dataclass(frozen=True)
class DetachedDraft:
    identity: bytes
    wire: bytes
    source: Capture
    target: Capture
    expected: SpaceState
    closed: bool
    stale: bool


@contextmanager
def _fd(fd: int) -> Iterator[int]:
    try:
        yield fd
    finally:
        os.close(fd)


def _configured(connection: sqlite3.Connection, *, read_only: bool = False) -> None:
    if read_only:
        connection.execute("PRAGMA query_only=ON")
    else:
        connection.execute("PRAGMA synchronous=EXTRA")
        if sys.platform == "darwin":
            connection.execute("PRAGMA fullfsync=ON")
            if connection.execute("PRAGMA fullfsync").fetchone() != (1,):
                raise StoreError("UnsupportedRuntime", "SQLite fullfsync unavailable")
    for setting in ("foreign_keys", "recursive_triggers"):
        connection.execute(f"PRAGMA {setting}=ON")
        if connection.execute(f"PRAGMA {setting}").fetchone() != (1,):
            raise StoreError("UnsupportedRuntime", f"{setting} unavailable")
    if not read_only and connection.execute("PRAGMA synchronous").fetchone() != (3,):
        raise StoreError("UnsupportedRuntime", "synchronous EXTRA unavailable")


def _repository(repository: RepositoryId) -> None:
    if type(repository) is not RepositoryId:
        raise TypeError("RepositoryId required")


class UnknownProfile(StoreError):
    def __init__(self) -> None:
        super().__init__("InvalidStore", "unknown detached format profile")


class DetachedStore:
    """Separate admission for the fresh detached-pending profile."""

    profile = detached_schema.PROFILE
    _marker_prefix = MARKER
    _allow_initialize = True
    _install_schema = staticmethod(detached_schema.install)

    def __init__(
        self, path: Path, repository: RepositoryId, timeout: float, read_only: bool
    ):
        _repository(repository)
        if type(timeout) not in (float, int) or not 0 <= timeout <= 5:
            raise ValueError("lock timeout requires 0..5 seconds")
        self.path = checked_path(path)
        check_runtime(path)
        self.repository = repository
        self.timeout = timeout
        self._read_only = read_only
        self.fault: Callable[[str], None] | None = None
        self._files = ObjectFiles(path, self._event, timeout)
        try:
            self._admit()
        except BaseException:
            self.close()
            raise

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        if not cls._allow_initialize:
            raise StoreError("InvalidStore", "profile is inspection-only")
        _repository(repository)
        if type(timeout) not in (float, int) or not 0 <= timeout <= 5:
            raise ValueError("lock timeout requires 0..5 seconds")
        path = checked_path(path)
        check_runtime(path)
        directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        with _errors(), _fd(os.open(path.parent, directory)) as parent:
            os.mkdir(path.name, 0o700, dir_fd=parent)
            with _fd(os.open(path.name, directory, dir_fd=parent)) as root:
                for name in ("objects", "locks"):
                    os.mkdir(name, 0o700, dir_fd=root)
                with _fd(os.open("locks", directory, dir_fd=root)) as locks:
                    for name in ("publication", "metadata-access"):
                        with _fd(
                            os.open(
                                name,
                                os.O_CREAT | os.O_EXCL | os.O_RDWR,
                                0o600,
                                dir_fd=locks,
                            )
                        ) as gate:
                            os.fsync(gate)
                    os.fsync(locks)
                with _fd(os.open("objects", directory, dir_fd=root)) as objects:
                    os.fsync(objects)
                with _fd(
                    os.open(DB, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600, dir_fd=root)
                ):
                    pass
                with closing(
                    sqlite3.connect(
                        (path / DB).as_uri() + "?mode=rw&vfs=unix",
                        uri=True,
                        autocommit=True,
                    )
                ) as connection:
                    if connection.execute("PRAGMA journal_mode=DELETE").fetchone() != (
                        "delete",
                    ):
                        raise StoreError(
                            "UnsupportedRuntime", "DELETE journal unavailable"
                        )
                    _configured(connection)
                    connection.execute("BEGIN IMMEDIATE")
                    try:
                        cls._install_schema(connection)
                        connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
                        connection.execute(
                            f"PRAGMA user_version={detached_schema.SCHEMA_VERSION}"
                        )
                        connection.execute(
                            "INSERT INTO repository VALUES(1,?,?)",
                            (repository.raw, cls.profile),
                        )
                        connection.execute("COMMIT")
                    except BaseException as error:
                        _rollback_after_error(connection, error)
                        raise
                with _fd(os.open(DB, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=root)) as db:
                    os.fsync(db)
                os.fsync(root)
                os.fsync(parent)
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                with _fd(os.open("FORMAT", flags, 0o400, dir_fd=root)) as marker:
                    raw = cls._marker_prefix + repository.hex().encode() + b"\n"
                    if os.write(marker, raw) != len(raw):
                        raise OSError("short FORMAT write")
                    os.fsync(marker)
                os.fsync(root)
                os.fsync(parent)
        return cls.open(path, repository, timeout=timeout)

    @classmethod
    def open(
        cls,
        path: Path,
        repository: RepositoryId,
        *,
        timeout: float = 1,
        read_only: bool = False,
    ) -> Self:
        with _errors():
            return cls(path, repository, timeout, read_only)

    def close(self) -> None:
        self._files.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()

    def _event(self, event: str) -> None:
        if self.fault is not None:
            self.fault(event)

    def _marker(self, *, sync: bool = False) -> None:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with _fd(os.open("FORMAT", flags, dir_fd=self._files.root)) as marker:
            info = os.fstat(marker)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o400
                or info.st_nlink != 1
            ):
                raise StoreError("InvalidStore", "invalid FORMAT marker file")
            prefix = self._marker_prefix
            raw = os.read(marker, len(prefix) + 66)
            if not raw.startswith(prefix):
                raise UnknownProfile()
            if raw != prefix + self.repository.hex().encode() + b"\n":
                raise StoreError("IdentityMismatch", "FORMAT repository mismatch")
            if sync:
                os.fsync(marker)

    def _admit(self) -> None:
        self._marker()
        with (
            self._files.locked("publication", read_only=True),
            self._files.locked("metadata-access", exclusive=True, read_only=True),
        ):
            self._marker()
            self._check_sidecars(read_only=self._read_only)
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with _fd(os.open(DB, flags, dir_fd=self._files.root)) as db:
                private_stat(db, directory=False)
                info = os.fstat(db)
                header = os.read(db, 100)
            if (
                info.st_nlink != 1
                or len(header) != 100
                or header[:16] != b"SQLite format 3\0"
                or int.from_bytes(header[68:72], "big") != APPLICATION_ID
                or int.from_bytes(header[60:64], "big")
                != detached_schema.SCHEMA_VERSION
            ):
                raise StoreError(
                    "InvalidStore", "unknown database header/application/version"
                )
            self._binding = (info.st_dev, info.st_ino)
            with self._connected(read_only=self._read_only) as connection:
                if (
                    connection.execute("PRAGMA integrity_check").fetchone() != ("ok",)
                    or connection.execute("PRAGMA foreign_key_check").fetchone()
                    is not None
                ):
                    raise StoreError(
                        "InvalidStore", "metadata integrity or ownership failure"
                    )
            if not self._read_only:
                self._files.check_binding()
                self._marker(sync=True)
                os.fsync(self._files.root)
                directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                with _fd(os.open(self.path.parent, directory)) as parent:
                    os.fsync(parent)

    def _check_sidecars(self, *, read_only: bool) -> None:
        for suffix in ("-journal", "-wal", "-shm"):
            try:
                info = os.stat(
                    DB + suffix, dir_fd=self._files.root, follow_symlinks=False
                )
            except FileNotFoundError:
                continue
            if (
                read_only
                or suffix != "-journal"
                or not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_nlink != 1
            ):
                raise StoreError(
                    "RecoveryRequired", "database sidecar requires separate recovery"
                )

    @contextmanager
    def _connected(self, *, read_only: bool) -> Iterator[sqlite3.Connection]:
        self._files.check_binding()
        # SQLite can leave a cold journal after recovering a writer. Query-only
        # connections may read it through SQLite, which still refuses hot recovery.
        self._check_sidecars(read_only=self._read_only)
        info = os.stat(DB, dir_fd=self._files.root, follow_symlinks=False)
        if (
            (info.st_dev, info.st_ino) != self._binding
            or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise StoreError("InvalidStore", "database binding changed")
        mode = "ro" if read_only else "rw"
        try:
            with closing(
                sqlite3.connect(
                    (self.path / DB).as_uri() + f"?mode={mode}&vfs=unix",
                    uri=True,
                    autocommit=True,
                    timeout=self.timeout,
                )
            ) as connection:
                _configured(connection, read_only=read_only)
                if read_only:
                    connection.execute("BEGIN")
                if (
                    connection.execute("PRAGMA application_id").fetchone()
                    != (APPLICATION_ID,)
                    or connection.execute("PRAGMA user_version").fetchone()
                    != (detached_schema.SCHEMA_VERSION,)
                    or connection.execute("PRAGMA journal_mode").fetchone()
                    != ("delete",)
                    or tuple(schema_rows(connection))
                    != detached_schema.expected_schema()
                ):
                    raise StoreError("InvalidStore", "unrecognized detached schema")
                if connection.execute("SELECT * FROM repository").fetchall() != [
                    (1, self.repository.raw, self.profile)
                ]:
                    raise StoreError(
                        "IdentityMismatch", "repository identity or profile mismatch"
                    )
                yield connection
        except sqlite3.OperationalError as error:
            if read_only and error.sqlite_errorcode == sqlite3.SQLITE_READONLY_ROLLBACK:
                raise StoreError("RecoveryRequired", "hot rollback journal") from error
            raise

    @contextmanager
    def _connection(self, *, read_only: bool = True) -> Iterator[sqlite3.Connection]:
        with (
            self._files.locked("metadata-access", read_only=read_only),
            self._connected(read_only=read_only) as conn,
        ):
            yield conn

    @contextmanager
    def _transaction(self, name: Write) -> Iterator[sqlite3.Connection]:
        with self._connection(read_only=False) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
                self._event(name + "-before-commit")
            except BaseException as error:
                _rollback_after_error(connection, error)
                raise
            try:
                connection.execute("COMMIT")
                self._event(name + "-committed")
            except (sqlite3.Error, OSError) as error:
                uncertain = StoreError(
                    "UncertainCommit", "reopen and resolve the original key"
                )
                _rollback_after_error(connection, uncertain)
                raise uncertain from error

    @contextmanager
    def _reader(self) -> Iterator[None]:
        with _errors(), self._files.locked("publication", read_only=True):
            yield

    @contextmanager
    def _writer(self, workspace: WorkspaceId) -> Iterator[None]:
        _workspace_id(workspace)
        if self._read_only:
            raise StoreError("InvalidStore", "read-only detached store")
        with (
            _errors(),
            self._files.locked("workspace-" + workspace.hex(), exclusive=True),
            self._files.locked("publication"),
        ):
            yield

    @staticmethod
    def _state(connection: sqlite3.Connection, space: WorkspaceId) -> SpaceState:
        row = connection.execute(
            "SELECT version,cursor,next_seq FROM space WHERE id=?", (space.raw,)
        ).fetchone()
        if row is None:
            raise ContentError(Code.UNAVAILABLE, "missing Space")
        version, cursor, next_seq = row
        return SpaceState(
            space,
            version,
            None if cursor is None else CaptureId(space, cursor),
            next_seq,
        )

    def workspace(self, space: WorkspaceId) -> SpaceState:
        _workspace_id(space)
        with self._reader(), self._connection() as connection:
            return self._state(connection, space)

    def register_workspace(self, space: WorkspaceId) -> SpaceState:
        with self._writer(space), self._transaction("workspace") as connection:
            connection.execute(
                "INSERT INTO space(id) VALUES(?) ON CONFLICT(id) DO NOTHING",
                (space.raw,),
            )
            return self._state(connection, space)

    @staticmethod
    def _capture(connection: sqlite3.Connection, identity: CaptureId) -> Capture:
        row = connection.execute(
            "SELECT parent,snapshot FROM save WHERE space=? AND seq=?",
            (identity.workspace.raw, identity.sequence),
        ).fetchone()
        if row is None:
            raise ContentError(Code.UNAVAILABLE, "missing exact Save")
        parent, root = row
        return Capture(
            identity,
            None if parent is None else CaptureId(identity.workspace, parent),
            SnapshotId(root),
        )

    @staticmethod
    def _request(
        connection: sqlite3.Connection, space: WorkspaceId, key: bytes
    ) -> SaveRequest | None:
        row = connection.execute(
            """SELECT r.digest,r.snapshot,r.expected_version,r.parent,r.state,r.changed,
                      r.result_seq,r.result_version,o.snapshot
               FROM save_request r LEFT JOIN root o USING(space,key)
               WHERE r.space=? AND r.key=?""",
            (space.raw, key),
        ).fetchone()
        if row is None:
            return None
        digest, raw, version, parent, state, changed, sequence, result_version, root = (
            row
        )
        snapshot = SnapshotId(raw)
        cursor = None if parent is None else CaptureId(space, parent)
        if root != raw or digest != _arguments(space, version, parent, snapshot):
            raise StoreError("InvalidStore", "invalid original request binding")
        if state == "pending":
            now = DetachedStore._state(connection, space)
            return SaveRequest(
                "pending",
                digest,
                snapshot,
                version,
                cursor,
                None,
                (now.version, now.cursor) == (version, cursor),
            )
        capture = CaptureId(space, sequence)
        retained = connection.execute(
            "SELECT parent,snapshot,key FROM save WHERE space=? AND seq=?",
            (space.raw, sequence),
        ).fetchone()
        if (
            retained is None
            or retained[1] != raw
            or (
                changed
                and (retained[0], retained[2], result_version)
                != (parent, key, version + 1)
            )
            or (not changed and (sequence, result_version) != (parent, version))
        ):
            raise StoreError("InvalidStore", "invalid completed result")
        return SaveRequest(
            "completed",
            digest,
            snapshot,
            version,
            cursor,
            CaptureResult(capture, snapshot, result_version, bool(changed)),
            None,
        )

    def _verify(
        self, snapshot: SnapshotId, canonical_manifests: set[ContentId] | None = None
    ) -> None:
        with self._closure_errors():
            content.Verifier(
                self._files.read_frame, _canonical_manifests=canonical_manifests
            ).verify_snapshot(snapshot)

    def _tree(
        self, snapshot: SnapshotId, *, max_file_bytes: int
    ) -> dict[tuple[bytes, ...], content.Entry]:
        with self._closure_errors():
            return content.Verifier(self._files.read_frame).snapshot(
                snapshot, max_file_bytes=max_file_bytes
            )

    @staticmethod
    @contextmanager
    def _closure_errors() -> Iterator[None]:
        try:
            yield
        except ContentError as error:
            if error.code not in (
                Code.UNAVAILABLE,
                Code.RESOURCE_LIMIT,
                Code.INTEGRITY,
            ):
                raise ContentError(Code.INTEGRITY, str(error)) from error
            raise

    def _availability(self, request: SaveRequest) -> SaveRequest:
        try:
            self._verify(request.snapshot)
        except ContentError as error:
            if error.code == Code.UNAVAILABLE:
                return replace(request, closure="missing", error=error.code)
            if error.code == Code.RESOURCE_LIMIT:
                return replace(request, closure="unverified", error=error.code)
            return replace(request, closure="invalid", error=error.code)
        except OSError as error:
            return replace(request, closure="unverified", error=io_error(error).code)
        except StoreError as error:
            if error.code not in ("StorageIO", "StorageFull"):
                raise
            return replace(request, closure="unverified", error=error.code)
        return replace(request, closure="verified")

    def inspect_request(self, space: WorkspaceId, key: bytes) -> SaveRequest | None:
        _workspace_id(space)
        _key(key)
        with self._reader():
            with self._connection() as connection:
                request = self._request(connection, space, key)
            return None if request is None else self._availability(request)

    def inspect_roots(
        self, space: WorkspaceId, *, after: bytes = b"", limit: int = 64
    ) -> tuple[tuple[bytes, SaveRequest], ...]:
        _workspace_id(space)
        if (
            type(after) is not bytes
            or len(after) > 128
            or type(limit) is not int
            or not 1 <= limit <= 256
        ):
            raise ValueError("root pagination bounds")
        with self._reader():
            with self._connection() as connection:
                self._state(connection, space)
                keys = connection.execute(
                    "SELECT key FROM root WHERE space=? AND key>? ORDER BY key LIMIT ?",
                    (space.raw, after, limit),
                ).fetchall()
                page = [(key, self._request(connection, space, key)) for (key,) in keys]
            result = []
            for key, request in page:
                if request is None:
                    raise StoreError("InvalidStore", "orphan root")
                result.append((key, self._availability(request)))
            return tuple(result)

    def _seal(self) -> None:
        try:
            os.fsync(self._files.root)
        except OSError as error:
            raise StoreError(
                "UncertainCommit", "cannot sync recovered database directory"
            ) from error

    def _publish(
        self,
        snapshot: SnapshotId,
        resolver: Resolver,
        *,
        reuse_existing: bool = False,
        observed_objects: tuple[StoredObjectId, ...] | None = None,
        canonical_manifests: set[ContentId] | None = None,
    ) -> None:
        published: set[StoredObjectId] = set()
        retained = False

        def get(identity: StoredObjectId) -> bytes | None:
            nonlocal retained
            if identity in published:
                return self._files.read_frame(identity)
            raw = resolver(identity)
            if raw is None:
                raw = self._files.read_frame(identity)
            if raw is None and self.profile in RECLAMATION_PROFILES:
                raw = self._files.read_quarantined(identity)
            if raw is not None:
                # The surrounding closure walk validates the exact synced frames.
                if reuse_existing and self._files.sync_existing(
                    identity, raw, sync_directory=False, verify_frame=False
                ):
                    retained = True
                else:
                    self._files.put(
                        identity,
                        len(raw),
                        (raw[i : i + 65536] for i in range(0, len(raw), 65536)),
                    )
                published.add(identity)
            return raw

        if observed_objects is None:
            content.Verifier(
                get, _canonical_manifests=canonical_manifests
            ).verify_snapshot(snapshot)
        else:
            # Native observation supplies the addresses from the detached scan.
            for identity in observed_objects:
                # Existing objects are read and checked against their address in
                # the retained closure below. Only missing frames need the spool.
                if reuse_existing and self._files.sync_present_frame(identity):
                    retained = True
                    continue
                if get(identity) is None:
                    raise ContentError(
                        Code.UNAVAILABLE,
                        f"verified observation object missing {identity.hex()}",
                    )
        if retained:
            self._files.sync_existing_directory()
        self._verify(snapshot, canonical_manifests)

    def _require_unowned(
        self, connection: sqlite3.Connection, space: WorkspaceId
    ) -> None:
        pass

    @staticmethod
    def _insert_pending(
        connection: sqlite3.Connection,
        expected: SpaceState,
        key: bytes,
        snapshot: SnapshotId,
    ) -> None:
        space = expected.workspace
        parent = None if expected.cursor is None else expected.cursor.sequence
        connection.execute(
            "INSERT INTO save_request VALUES(?,?,?,?,?,?,'pending',NULL,NULL,NULL)",
            (
                space.raw,
                key,
                _arguments(space, expected.version, parent, snapshot),
                expected.version,
                parent,
                snapshot.raw,
            ),
        )
        connection.execute(
            "INSERT INTO root VALUES(?,?,?)", (space.raw, key, snapshot.raw)
        )

    def append_capture(
        self,
        space: WorkspaceId,
        snapshot: SnapshotId,
        resolver: Resolver,
        *,
        expected: SpaceState,
        key: bytes,
    ) -> CaptureResult:
        _key(key)
        if (
            type(snapshot) is not SnapshotId
            or type(expected) is not SpaceState
            or expected.workspace != space
        ):
            raise TypeError("exact SnapshotId and same-Space preimage required")
        with self._writer(space):
            return self._append_capture_locked(
                space, snapshot, resolver, expected=expected, key=key
            )

    def _append_capture_locked(
        self,
        space: WorkspaceId,
        snapshot: SnapshotId,
        resolver: Resolver,
        *,
        expected: SpaceState,
        key: bytes,
        reuse_existing: bool = False,
        observed_objects: tuple[StoredObjectId, ...] | None = None,
        canonical_manifests: set[ContentId] | None = None,
    ) -> CaptureResult:
        parent = None if expected.cursor is None else expected.cursor.sequence
        digest = _arguments(space, expected.version, parent, snapshot)
        with self._transaction("pending") as connection:
            request = self._request(connection, space, key)
            if request is not None and request.digest != digest:
                raise StoreError(
                    "RequestMismatch", "same key has different frozen arguments"
                )
            if request is None or request.result is None:
                self._require_unowned(connection, space)
                if self._state(connection, space) != expected:
                    raise StoreError("Stale", "Space preimage changed")
            if request is None:
                self._insert_pending(connection, expected, key, snapshot)
        if request is not None:
            self._seal()
            if request.result is not None:
                self._verify(snapshot, canonical_manifests)
                return request.result
        self._publish(
            snapshot,
            resolver,
            reuse_existing=reuse_existing,
            observed_objects=observed_objects,
            canonical_manifests=canonical_manifests,
        )
        self._event("objects-durable")
        with self._transaction("completion") as connection:
            request = self._request(connection, space, key)
            if (
                request is None
                or request.state != "pending"
                or request.digest != digest
            ):
                raise StoreError("InvalidStore", "pending ownership changed")
            if self._state(connection, space) != expected:
                raise StoreError("Stale", "Space preimage changed")
            changed = (
                expected.cursor is None
                or self._capture(connection, expected.cursor).snapshot != snapshot
            )
            sequence = expected.next_sequence if changed else parent
            version = expected.version + int(changed)
            if sequence is None or version > MAX_SEQUENCE:
                raise StoreError("Exhausted", "Save allocation exhausted")
            connection.execute(
                """UPDATE save_request SET state='completed',changed=?,result_seq=?,result_version=?
                   WHERE space=? AND key=?""",
                (int(changed), sequence, version, space.raw, key),
            )
            return CaptureResult(CaptureId(space, sequence), snapshot, version, changed)

    def history(
        self, space: WorkspaceId, *, after: int = -1, limit: int = 1000
    ) -> tuple[Capture, ...]:
        _workspace_id(space)
        self._history_bounds(after, limit)
        with self._reader(), self._connection() as connection:
            self._state(connection, space)
            return self._history(connection, space, after, limit)

    @staticmethod
    def _history_bounds(after: int, limit: int) -> None:
        if (
            type(after) is not int
            or not -1 <= after < MAX_SEQUENCE
            or type(limit) is not int
            or not 1 <= limit <= 10000
        ):
            raise ValueError("history pagination bounds")

    @staticmethod
    def _history(
        connection: sqlite3.Connection, space: WorkspaceId, after: int, limit: int
    ) -> tuple[Capture, ...]:
        return tuple(
            Capture(
                CaptureId(space, seq),
                None if parent is None else CaptureId(space, parent),
                SnapshotId(raw),
            )
            for seq, parent, raw in connection.execute(
                "SELECT seq,parent,snapshot FROM save WHERE space=? AND seq>? ORDER BY seq LIMIT ?",
                (space.raw, after, limit),
            )
        )

    def read_snapshot(
        self, capture: CaptureId, *, max_file_bytes: int = 0
    ) -> dict[tuple[bytes, ...], content.Entry]:
        if type(capture) is not CaptureId:
            raise TypeError("CaptureId required")
        with self._reader():
            with self._connection() as connection:
                snapshot = self._capture(connection, capture).snapshot
            return self._tree(snapshot, max_file_bytes=max_file_bytes)

    def _draft_wire(
        self, expected: SpaceState, source: Capture, target: Capture
    ) -> bytes:
        return codec.encode(
            [
                9,
                1,
                self.repository.raw,
                expected.workspace.raw,
                expected.version,
                source.identity.sequence,
                expected.next_sequence,
                source.snapshot.raw,
                target.identity.sequence,
                target.snapshot.raw,
            ]
        )

    def _draft(
        self, connection: sqlite3.Connection, space: WorkspaceId, key: bytes
    ) -> DetachedDraft | None:
        row = connection.execute(
            """SELECT d.id,d.wire,d.expected_version,d.source_seq,d.expected_next,d.source_state,
                      d.target_seq,d.target_state,c.draft IS NOT NULL
               FROM restore_draft d LEFT JOIN draft_close c ON c.draft=d.id
               WHERE d.space=? AND d.key=?""",
            (space.raw, key),
        ).fetchone()
        if row is None:
            return None
        (
            identity,
            wire,
            version,
            source_seq,
            next_seq,
            source_state,
            target_seq,
            target_state,
            closed,
        ) = row
        source = self._capture(connection, CaptureId(space, source_seq))
        target = self._capture(connection, CaptureId(space, target_seq))
        expected = SpaceState(space, version, source.identity, next_seq)
        if (
            (source.snapshot.raw, target.snapshot.raw) != (source_state, target_state)
            or self._draft_wire(expected, source, target) != wire
            or hashlib.sha256(DRAFT_DOMAIN + wire).digest() != identity
        ):
            raise StoreError("InvalidStore", "detached draft binding changed")
        return DetachedDraft(
            identity,
            wire,
            source,
            target,
            expected,
            bool(closed),
            self._state(connection, space) != expected,
        )

    def inspect_draft(self, space: WorkspaceId, key: bytes) -> DetachedDraft | None:
        _workspace_id(space)
        _key(key)
        with self._reader():
            with self._connection() as connection:
                draft = self._draft(connection, space, key)
            if draft is not None:
                self._verify(draft.source.snapshot)
                self._verify(draft.target.snapshot)
            return draft

    def create_draft(
        self, expected: SpaceState, target: CaptureId, *, key: bytes
    ) -> DetachedDraft:
        _key(key)
        if type(expected) is not SpaceState or type(target) is not CaptureId:
            raise TypeError("draft requires same-Space exact Saves")
        if target.workspace != expected.workspace:
            raise ContentError(
                Code.INVALID_CONTENT, "draft target belongs to another Space"
            )
        space = expected.workspace
        with self._writer(space):
            with self._connection(read_only=False) as connection:
                draft = self._draft(connection, space, key)
                if draft is not None and (
                    draft.expected != expected or draft.target.identity != target
                ):
                    raise StoreError(
                        "RequestMismatch", "same key has different draft inputs"
                    )
                if draft is None and self._state(connection, space) != expected:
                    raise StoreError("Stale", "Space preimage changed")
                if expected.cursor is None:
                    raise ContentError(Code.UNAVAILABLE, "draft requires a source Save")
                source = self._capture(connection, expected.cursor)
                destination = self._capture(connection, target)
            self._verify(source.snapshot)
            self._verify(destination.snapshot)
            if draft is not None:
                self._seal()
                return draft
            wire = self._draft_wire(expected, source, destination)
            identity = hashlib.sha256(DRAFT_DOMAIN + wire).digest()
            with self._transaction("draft") as connection:
                if connection.execute(
                    "SELECT 1 FROM restore_draft WHERE id=?", (identity,)
                ).fetchone():
                    raise StoreError(
                        "RequestMismatch", "exact draft already has a different key"
                    )
                connection.execute(
                    "INSERT INTO restore_draft VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        identity,
                        space.raw,
                        key,
                        expected.version,
                        source.identity.sequence,
                        expected.next_sequence,
                        source.snapshot.raw,
                        target.sequence,
                        destination.snapshot.raw,
                        wire,
                    ),
                )
            return DetachedDraft(
                identity, wire, source, destination, expected, False, False
            )

    def close_draft(self, space: WorkspaceId, key: bytes) -> DetachedDraft:
        _key(key)
        with self._writer(space):
            with self._connection(read_only=False) as connection:
                draft = self._draft(connection, space, key)
            if draft is None:
                raise ContentError(Code.UNAVAILABLE, "missing draft")
            if draft.closed:
                self._seal()
                return draft
            with self._transaction("close-draft") as connection:
                connection.execute(
                    "INSERT INTO draft_close VALUES(?)", (draft.identity,)
                )
            return replace(draft, closed=True)
