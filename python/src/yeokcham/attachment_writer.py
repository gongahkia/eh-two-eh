"""Space attachment with exact native ownership and original-token recovery."""

import fcntl
import hashlib
import os
import sqlite3
import sys
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Self

from . import _attachment_linux as native
from . import _observation_darwin as apfs
from . import attachment_schema, codec, content
from . import observation as obs
from ._native_observation import files
from ._native_rename import rename_noreplace
from .attachment_control import (
    CLAIM_DOMAIN,
    INITIAL_STATE,
    SEAL_DOMAIN,
    AttachmentBinding,
    AttachmentClaim,
    AttachmentClaimId,
    AttachmentSeal,
    AttachmentSealId,
    AttachmentToken,
    NativeKey,
    _component,
)
from .attachment_reader import (
    MAX_METADATA_BYTES,
    AttachmentEvidence,
    RecordedPhase,
    _AttachmentMetadata,
)
from .detached_store import DB, DetachedStore, SpaceState, _configured
from .errors import Code, ContentError
from .identities import ContentId, RepositoryId, SnapshotId, TreeId, WorkspaceId
from .object_files import StoreError, private_stat
from .private_store import _key, _rollback_after_error

if TYPE_CHECKING:
    from .restore_stage import StageState


@dataclass(frozen=True)
class AttachmentReceipt:
    """Verified result of this invocation's native and SQLite sync sequence."""

    claim: AttachmentClaimId
    seal: AttachmentSealId


class _WritableMetadata(_AttachmentMetadata):
    _allow_initialize = True
    _install_schema = staticmethod(attachment_schema.install)

    def _require_in_place_binding(
        self, db: sqlite3.Connection, space: WorkspaceId, rebind: bytes | None
    ) -> None:
        """Check profile-specific change of the live attachment authority."""

    def _restore_intent_attachment(
        self, db: sqlite3.Connection, space: WorkspaceId
    ) -> tuple[AttachmentEvidence | None, bytes | None]:
        self._require_in_place_binding(db, space, None)
        return self._claim_evidence(db, space), None

    def _record_restore_binding(
        self,
        db: sqlite3.Connection,
        space: WorkspaceId,
        intent: bytes,
        rebind: bytes | None,
    ) -> None:
        if rebind is not None:
            raise StoreError("InvalidStore", "profile lacks restore rebind authority")

    def __init__(
        self, path: Path, repository: RepositoryId, timeout: float, read_only: bool
    ) -> None:
        if read_only:
            raise ValueError("use AttachmentReader for read-only admission")
        DetachedStore.__init__(self, path, repository, timeout, read_only=False)

    def _check_sidecars(self, *, read_only: bool) -> None:
        super()._check_sidecars(read_only=read_only)
        if not read_only:
            try:
                journal = os.stat(
                    DB + "-journal", dir_fd=self._files.root, follow_symlinks=False
                )
            except FileNotFoundError:
                return
            if (
                journal.st_mode & 0o7777 != 0o600
                or journal.st_dev != self._files.binding.st_dev
            ):
                raise StoreError("RecoveryRequired", "unqualified rollback journal")

    def _check_member(self) -> None:
        self._files.check_binding()
        member = os.stat(DB, dir_fd=self._files.root, follow_symlinks=False)
        if (member.st_dev, member.st_ino) != self._binding:
            raise StoreError("InvalidStore", "attachment database binding changed")

    @contextmanager
    def _connected(self, *, read_only: bool) -> Iterator[sqlite3.Connection]:
        if read_only and not native._present(
            self._files.root, (DB + "-journal").encode("ascii")
        ):
            with super()._connected(read_only=True) as db:
                yield db
            return
        # Admit the frozen schema and repository from the pinned main image
        # before SQLite evaluates a rollback journal at the pathname.
        with self._inspect_image(allow_rollback_journal=True):
            pass
        self._check_member()
        mode = "ro" if read_only else "rw"
        try:
            with closing(
                sqlite3.connect(
                    (self.path / DB).as_uri() + f"?mode={mode}&vfs=unix",
                    uri=True,
                    autocommit=True,
                    timeout=self.timeout,
                )
            ) as db:
                self._check_member()
                self._check_sidecars(read_only=False)
                db.execute("PRAGMA trusted_schema=OFF")
                _configured(db, read_only=read_only)
                if read_only:
                    # SQLite may leave a cold journal after recovery. Only the
                    # SQLite VFS can decide whether a read needs another recovery.
                    db.execute("BEGIN")
                if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                    raise StoreError(
                        "InvalidStore", "unqualified attachment journal mode"
                    )
                self._check_profile(db)
                if not read_only:
                    page_size = db.execute("PRAGMA page_size").fetchone()[0]
                    limit = MAX_METADATA_BYTES // page_size
                    if db.execute(f"PRAGMA max_page_count={limit}").fetchone() != (
                        limit,
                    ):
                        raise ContentError(
                            Code.RESOURCE_LIMIT, "attachment metadata page cap"
                        )
                yield db
        except sqlite3.OperationalError as error:
            if read_only and error.sqlite_errorcode == sqlite3.SQLITE_READONLY_ROLLBACK:
                raise StoreError(
                    "RecoveryRequired", "hot attachment journal"
                ) from error
            raise

    def _seal_database(self) -> None:
        # No live SQLite connection here. Closing another fd for the same
        # inode during a transaction can release its POSIX record locks.
        with obs._fd(
            os.open(DB, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self._files.root)
        ) as fd:
            private_stat(fd, directory=False)
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) != self._binding or info.st_nlink != 1:
                raise StoreError("InvalidStore", "attachment database binding changed")
            try:
                os.fsync(fd)
                os.fsync(self._files.root)
            except OSError as error:
                raise StoreError(
                    "UncertainCommit", "attachment database sync failed"
                ) from error

    def activate(
        self,
        evidence: AttachmentEvidence,
        *,
        on_activation: Callable[[sqlite3.Connection], None] | None = None,
    ) -> AttachmentReceipt:
        seal = evidence.seal
        assert seal is not None
        claim = evidence.claim
        with self._files.locked("metadata-access", exclusive=True, read_only=True):
            with self._connected(read_only=False) as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    if self._claim_evidence(db, claim.workspace) != evidence:
                        raise StoreError(
                            "RecoveryRequired", "original attachment evidence changed"
                        )
                    if evidence.phase is RecordedPhase.SEALED:
                        db.execute(
                            "INSERT INTO attachment_active VALUES(?,?)",
                            (claim.identity.raw, seal.identity.raw),
                        )
                        if on_activation is not None:
                            on_activation(db)
                except BaseException as error:
                    _rollback_after_error(db, error)
                    raise
                try:
                    db.execute("COMMIT")
                except (OSError, sqlite3.Error) as error:
                    uncertain = StoreError(
                        "UncertainCommit", "retry the original attachment token"
                    )
                    _rollback_after_error(db, uncertain)
                    raise uncertain from error
            self._seal_database()
            with self._inspect_image() as db:
                if self._claim_evidence(db, claim.workspace) != AttachmentEvidence(
                    claim, seal, RecordedPhase.ACTIVATION
                ):
                    raise StoreError(
                        "RecoveryRequired",
                        "attachment activation could not be confirmed",
                    )
        return AttachmentReceipt(claim.identity, seal.identity)

    def claim(
        self,
        space: WorkspaceId,
        key: bytes,
        token: AttachmentToken,
        parent: AttachmentBinding,
        staging: AttachmentBinding,
        leaf: bytes,
        initial: SnapshotId | None = None,
        *,
        adopted: NativeKey | None = None,
        adoption_volume: tuple[bytes, bytes] | None = None,
    ) -> AttachmentEvidence:
        left, right = parent.value(), staging.value()
        state = initial or INITIAL_STATE
        fields: list[codec.Value] = [
            12,
            3 if adopted is not None else (1 if initial is None else 2),
            self.repository.raw,
            space.raw,
            token.raw,
            key,
            left,
            leaf,
            right,
            state.raw,
        ]
        if adopted is not None:
            fields.append(adopted.value())
        if adoption_volume is not None:
            if adopted is None:
                raise ValueError("stable adoption volume needs the existing root")
            fields[1] = 4
            fields.append(list(adoption_volume))
        wire = codec.encode(fields)
        identity = hashlib.sha256(CLAIM_DOMAIN + wire).digest()
        with self._transaction("attachment-claim") as db:
            self._state(db, space)
            try:
                db.execute(
                    "INSERT INTO attachment_claim VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        identity,
                        space.raw,
                        key,
                        token.raw,
                        codec.encode(left),
                        codec.encode(right),
                        leaf,
                        state.raw,
                        wire,
                    ),
                )
            except sqlite3.IntegrityError as error:
                if error.sqlite_errorcode in (
                    sqlite3.SQLITE_CONSTRAINT_UNIQUE,
                    sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY,
                ):
                    raise StoreError(
                        "RecoveryRequired", "attachment slot or token already claimed"
                    ) from error
                raise
            evidence = self._claim_evidence(db, space)
            assert evidence is not None
        return evidence

    def record_seal(
        self,
        evidence: AttachmentEvidence,
        seal: AttachmentSeal,
    ) -> AttachmentEvidence:
        claim = evidence.claim
        with self._transaction("attachment-seal") as db:
            if self._claim_evidence(db, claim.workspace) != evidence:
                raise StoreError(
                    "RecoveryRequired", "original attachment claim changed"
                )
            db.execute(
                "INSERT INTO attachment_seal VALUES(?,?,?,?,?,?)",
                (
                    claim.identity.raw,
                    seal.identity.raw,
                    codec.encode(seal.root.value()),
                    codec.encode(seal.metadata.value()),
                    codec.encode(seal.marker_key.value()),
                    seal.marker,
                ),
            )
        return AttachmentEvidence(claim, seal, RecordedPhase.SEALED)


@contextmanager
def _native_errors() -> Iterator[None]:
    try:
        yield
    except native._Mismatch as error:
        raise StoreError("RecoveryRequired", error.placement.value) from error
    except (obs._Refusal, OSError, ValueError) as error:
        raise StoreError(
            "RecoveryRequired", f"attachment native check failed: {error}"
        ) from error


@contextmanager
def _placement_lock() -> Iterator[None]:
    # The scope root is shared by every attachment writer on this volume.
    root = (
        apfs.open_root()
        if sys.platform == "darwin"
        else obs._fd(os.open(b"/home", files.DIRECTORY))
    )
    with root as home:
        fcntl.flock(home, fcntl.LOCK_EX)
        yield


@contextmanager
def _parents(
    claim: AttachmentClaim,
    protected: frozenset[obs.NativeIdentity],
) -> Iterator[tuple[int, int, bytes]]:
    boot = native.boot_id()
    if boot != claim.parent.keys[0].boot:
        raise native._Mismatch(native.Placement.RECOVERY_REQUIRED)
    with (
        native._anchor(claim.parent, boot, protected) as parent,
        native._anchor(claim.staging, boot, protected) as staging,
    ):
        if files.casefold(parent) or files.casefold(staging):
            raise native._Mismatch(native.Placement.RECOVERY_REQUIRED)
        yield parent, staging, boot


@contextmanager
def _exact_image(
    parent: int,
    name: bytes,
    boot: bytes,
    seal: AttachmentSeal,
    *,
    empty: bool,
) -> Iterator[tuple[int, int, int]]:
    with (
        obs._fd(files.open_at(parent, name, files.DIRECTORY)) as root,
        native._marker_evidence(root, boot, seal) as (marker, metadata),
    ):
        if empty:
            with os.scandir(root) as entries:
                first = next(entries, None)
                if (
                    first is None
                    or os.fsencode(first.name) != native._META
                    or next(entries, None)
                ):
                    raise native._Mismatch(native.Placement.FOREIGN_OR_SUBSTITUTED)
        yield marker, metadata, root


def _verify_seed(
    metadata: _WritableMetadata,
    claim: AttachmentClaim,
    parent: int,
    leaf: bytes,
    boot: bytes,
    seal: AttachmentSeal,
    contents: obs._ExpectedContents,
    *,
    sync: bool,
) -> None:
    from .restore_stage import _check_stage_permissions, _sync_stage_tree, surveyed
    from .restore_staged_plan import _keys

    @contextmanager
    def bind() -> Iterator[tuple[int, ...]]:
        with (
            obs._fd(os.open(b"/", files.DIRECTORY)) as system,
            _exact_image(parent, leaf, boot, seal, empty=False) as (_, _, root),
        ):
            if native._present(root, b".git"):
                raise native._Mismatch(native.Placement.FOREIGN_OR_SUBSTITUTED)
            yield system, parent, root

    def key(fd: int) -> NativeKey:
        return native._key(fd, boot, allow_symlink=True)

    with obs._observe_bound(
        b"seeded attachment",
        bind,
        metadata._capture_export_limits,
        frozenset(),
        root_metadata=native._META,
        native_key=key,
        copy_ignore_bytes=True,
        # The verified target supplies a Content ID only for matching file bytes.
        # Both native passes reconstruct or confirm the exact installed State.
        _verify_detached=False,
        _retain_frames=False,
        _expected_contents=contents,
    ) as observed:
        if (
            isinstance(observed, obs.ObservationRefused)
            and observed.code is Code.INTEGRITY
        ):
            raise StoreError("RecoveryRequired", "seeded attachment State differs")
        verified = surveyed(observed)
        if verified.snapshot != claim.initial_state:
            raise StoreError("RecoveryRequired", "seeded attachment State differs")
        _check_stage_permissions(verified.evidence)
        _keys(verified.evidence, seal.root)
        if sync:
            with bind() as chain:
                _sync_stage_tree(chain[-1], verified.evidence, key)


def _require_absent(parent: int, leaf: bytes) -> None:
    if native._present(parent, leaf):
        raise native._Mismatch(native.Placement.FOREIGN_OR_SUBSTITUTED)


def _write_marker(
    claim: AttachmentClaim,
    boot: bytes,
    root: NativeKey,
    marker_parent: int,
    *,
    project_key: Callable[[NativeKey], NativeKey] | None = None,
) -> AttachmentSeal:
    seal_wire = codec.encode([11, 2, claim.identity.raw, root.value()])
    identity = hashlib.sha256(SEAL_DOMAIN + seal_wire).digest()
    marker_bytes = codec.encode(
        [10, 2, claim.repository.raw, claim.workspace.raw, claim.token.raw, identity]
    )
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    with obs._fd(os.open(native._MARKER, flags, 0o400, dir_fd=marker_parent)) as marker:
        if os.write(marker, marker_bytes) != len(marker_bytes):
            raise OSError("short attachment marker write")
        metadata_key = native._key(marker_parent, boot)
        marker_key = native._key(marker, boot)
        if project_key is not None:
            metadata_key, marker_key = (
                project_key(metadata_key),
                project_key(marker_key),
            )
        seal = AttachmentSeal.from_projection(
            claim,
            identity,
            codec.encode(root.value()),
            codec.encode(metadata_key.value()),
            codec.encode(marker_key.value()),
            marker_bytes,
        )
        os.fsync(marker)
    os.fsync(marker_parent)
    return seal


def _stage_image(
    metadata: _WritableMetadata,
    claim: AttachmentClaim,
    protected: frozenset[obs.NativeIdentity],
    target: "StageState | None",
    contents: obs._ExpectedContents,
) -> AttachmentSeal:
    from .restore_stage import _write_entry

    empty = not claim.seeded
    assert empty == (target is None)
    stage_name = claim.token.hex().encode("ascii")
    # Fence this private staging tree before it contains any project bytes.
    with _placement_lock(), _parents(claim, protected) as (parent, staging, boot):
        _require_absent(parent, claim.leaf)
        # A surviving unsealed stage is retained for recovery.
        os.mkdir(stage_name, 0o700, dir_fd=staging)
        with obs._fd(files.open_at(staging, stage_name, files.DIRECTORY)) as root:
            root_key = native._key(root, boot)
            os.mkdir(native._META, 0o700, dir_fd=root)
            with obs._fd(
                files.open_at(root, native._META, files.DIRECTORY)
            ) as marker_parent:
                seal = _write_marker(claim, boot, root_key, marker_parent)
            os.fsync(root)
            os.fsync(staging)
        if empty:
            with _exact_image(staging, stage_name, boot, seal, empty=True):
                pass
    if target is not None:
        with _parents(claim, protected) as (_, staging, boot):
            with _exact_image(staging, stage_name, boot, seal, empty=False) as (
                _,
                _,
                root,
            ):
                for path in target.children.get((), ()):
                    _write_entry(root, path[-1], target, path)
                os.fsync(root)
            _verify_seed(
                metadata, claim, staging, stage_name, boot, seal, contents, sync=False
            )
    return seal


def _publish_staged(
    metadata: _WritableMetadata,
    evidence: AttachmentEvidence,
    protected: frozenset[obs.NativeIdentity],
    contents: obs._ExpectedContents,
) -> None:
    claim, seal = evidence.claim, evidence.seal
    assert seal is not None
    stage_name = claim.token.hex().encode("ascii")
    with _parents(claim, protected) as (parent, staging, boot):
        if not native._present(staging, stage_name):
            return
        if evidence.phase is not RecordedPhase.SEALED:
            raise native._Mismatch(native.Placement.FOREIGN_OR_SUBSTITUTED)
        _require_absent(parent, claim.leaf)
        empty = not claim.seeded
        if not empty:
            _verify_seed(
                metadata, claim, staging, stage_name, boot, seal, contents, sync=False
            )
        with _exact_image(staging, stage_name, boot, seal, empty=empty):
            # RENAME_NOREPLACE arbitrates the destination slot across stores.
            rename_noreplace(staging, stage_name, parent, claim.leaf)
        if not empty:
            metadata._event("attachment-seed-published")


def _verify_installed(
    metadata: _WritableMetadata,
    evidence: AttachmentEvidence,
    protected: frozenset[obs.NativeIdentity],
    contents: obs._ExpectedContents,
    *,
    sync: bool,
) -> None:
    claim, seal = evidence.claim, evidence.seal
    assert seal is not None
    with _parents(claim, protected) as (parent, staging, boot):
        _require_absent(staging, claim.token.hex().encode("ascii"))
        empty = not claim.seeded
        if not empty and evidence.phase is RecordedPhase.SEALED:
            _verify_seed(
                metadata, claim, parent, claim.leaf, boot, seal, contents, sync=sync
            )
        with _exact_image(parent, claim.leaf, boot, seal, empty=empty) as native_files:
            if sync:
                for fd in (*native_files, staging, parent):
                    os.fsync(fd)


def _capture_parent(
    parts: tuple[bytes, ...],
    boot: bytes,
    protected: frozenset[obs.NativeIdentity],
) -> AttachmentBinding:
    with obs._binding(parts, protected) as chain:
        private_stat(chain[-1], directory=True)
        if files.casefold(chain[-1]):
            raise native._Mismatch(native.Placement.RECOVERY_REQUIRED)
        return AttachmentBinding(
            parts, tuple(native._key(fd, boot) for fd in chain[1:])
        )


def _store_overlap(
    store: Path,
    parent: AttachmentBinding,
    staging: AttachmentBinding,
) -> None:
    directory = store.parent
    parts = (
        ()
        if os.fsencode(directory) == obs.native_root()
        else obs._components(os.fsencode(directory))
    )
    with obs._binding(parts, frozenset()) as chain:
        keys = {native._key(fd, parent.keys[0].boot) for fd in chain[1:]}
    if parent.keys[-1] in keys or staging.keys[-1] in keys:
        raise native._Mismatch(native.Placement.FOREIGN_OR_SUBSTITUTED)


class AttachmentWriter:
    """Provision and recover an absent-only attachment under its Space lock."""

    def __init__(self, metadata: _WritableMetadata):
        self._metadata = metadata

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_WritableMetadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_WritableMetadata.open(path, repository, timeout=timeout))

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._metadata.close()

    def register_workspace(self, space: WorkspaceId) -> SpaceState:
        return self._metadata.register_workspace(space)

    @staticmethod
    def _validate_request(key: bytes, token: AttachmentToken) -> None:
        _key(key)
        if type(token) is not AttachmentToken:
            raise TypeError("AttachmentToken required")

    def attach(
        self,
        space: WorkspaceId,
        *,
        parent: Path,
        staging: Path,
        leaf: bytes,
        key: bytes,
        token: AttachmentToken,
    ) -> AttachmentReceipt:
        """Attach a new child directory, or replay its exact original request."""
        return self._attach(
            space,
            parent=parent,
            staging=staging,
            leaf=leaf,
            key=key,
            token=token,
            initial=None,
        )

    def _attach(
        self,
        space: WorkspaceId,
        *,
        parent: Path,
        staging: Path,
        leaf: bytes,
        key: bytes,
        token: AttachmentToken,
        initial: SnapshotId | None,
        canonical_manifests: set[ContentId] | None = None,
    ) -> AttachmentReceipt:
        self._validate_request(key, token)
        _component(leaf, first=True)
        metadata = self._metadata
        if initial is not None and not metadata._seeded_attachment:
            raise ContentError(Code.UNSUPPORTED, "seeded attachment profile required")
        if initial is not None and canonical_manifests is None:
            canonical_manifests = set()
        with metadata._writer(space), _native_errors():
            parent_parts = obs._components(os.fsencode(parent))
            stage_parts = obs._components(os.fsencode(staging))
            obs._components(os.fsencode(parent) + b"/" + leaf)
            with metadata._connection(read_only=False) as db:
                evidence = metadata._claim_evidence(db, space)
            if evidence is None:
                protected = metadata._protected_directories()
                boot = native.boot_id()
                target = _capture_parent(parent_parts, boot, protected)
                stage = _capture_parent(stage_parts, boot, protected)
                _store_overlap(metadata.path, target, stage)
                if (
                    target.keys[0] != stage.keys[0]
                    or target.keys[-1] in stage.keys
                    or stage.keys[-1] in target.keys
                ):
                    raise StoreError(
                        "RecoveryRequired", "overlapping attachment parents"
                    )
                with (
                    native._anchor(target, boot, protected) as destination,
                    native._anchor(stage, boot, protected) as scratch,
                ):
                    _require_absent(destination, leaf)
                    _require_absent(scratch, token.hex().encode("ascii"))
                if initial is None:
                    tree = content.encode_tree([])
                    tree_id = codec.object_id(tree)
                    snapshot = content.encode_snapshot(TreeId(tree_id.raw))
                    objects = {tree_id: tree, codec.object_id(snapshot): snapshot}
                    metadata._publish(INITIAL_STATE, objects.get)
                else:
                    metadata._verify(initial, canonical_manifests)
                evidence = metadata.claim(
                    space, key, token, target, stage, leaf, initial
                )
            original = evidence.claim
            if original.adopted is not None:
                raise StoreError(
                    "RequestMismatch", "original request adopted an existing directory"
                )
            if (
                original.parent.components,
                original.staging.components,
                original.leaf,
                original.initial_state if original.seeded else None,
            ) != (parent_parts, stage_parts, leaf, initial):
                raise StoreError(
                    "RequestMismatch", "original attachment placement required"
                )
            return self._resume(evidence, key, token, canonical_manifests)

    def resume(
        self, space: WorkspaceId, *, key: bytes, token: AttachmentToken
    ) -> AttachmentReceipt:
        self._validate_request(key, token)
        metadata = self._metadata
        with metadata._writer(space), _native_errors():
            with metadata._connection(read_only=False) as db:
                evidence = metadata._claim_evidence(db, space)
            if evidence is None:
                raise StoreError("RecoveryRequired", "no original attachment claim")
            return self._resume(evidence, key, token)

    def _resume(
        self,
        evidence: AttachmentEvidence,
        key: bytes,
        token: AttachmentToken,
        canonical_manifests: set[ContentId] | None = None,
    ) -> AttachmentReceipt:
        claim = evidence.claim
        if (claim.request, claim.token) != (key, token):
            raise StoreError(
                "RequestMismatch", "original attachment key and token required"
            )
        metadata = self._metadata
        if claim.adopted is not None:
            from .attachment_adoption import resume_adoption

            return resume_adoption(metadata, evidence)
        protected = metadata._protected_directories()
        _store_overlap(metadata.path, claim.parent, claim.staging)
        target = None
        contents: obs._ExpectedContents = {}
        if claim.seeded and evidence.phase is not RecordedPhase.ACTIVATION:
            from .restore_stage import load_copy_out_state

            target = load_copy_out_state(
                claim.initial_state,
                metadata._files.read_frame,
                limits=metadata._capture_export_limits,
                canonical_manifests=canonical_manifests,
            )
            for path, entry in target.entries.items():
                if isinstance(entry.reference, ContentId):
                    assert entry.data is not None
                    contents[path] = (
                        entry.reference,
                        hashlib.sha256(entry.data).digest(),
                    )
        else:
            metadata._verify(claim.initial_state, canonical_manifests)
        if evidence.seal is None:
            evidence = metadata.record_seal(
                evidence, _stage_image(metadata, claim, protected, target, contents)
            )
        # A sealed private stage does not claim its destination. Serialize
        # only the placement step and recheck the destination inside it.
        with _placement_lock():
            _publish_staged(metadata, evidence, protected, contents)
        _verify_installed(metadata, evidence, protected, contents, sync=True)
        _verify_installed(metadata, evidence, protected, contents, sync=False)
        result = metadata.activate(evidence)
        _verify_installed(metadata, evidence, protected, contents, sync=False)
        return result

    def adopt(
        self,
        space: WorkspaceId,
        *,
        parent: Path,
        staging: Path,
        leaf: bytes,
        key: bytes,
        token: AttachmentToken,
    ) -> AttachmentReceipt:
        from .attachment_adoption import adopt

        self._validate_request(key, token)
        _component(leaf, first=True)
        return adopt(self, space, parent, staging, leaf, key, token)
