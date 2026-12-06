"""Read-only inspection of reference-profile Space attachment and history."""

import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Self

from . import (
    _attachment_linux,
    attachment_schema,
    content,
    detached_schema,
    restore_selection_schema,
)
from ._attachment_linux import Placement
from .attachment_control import AttachmentClaim, AttachmentSeal
from .detached_store import (
    DB,
    DetachedDraft,
    DetachedStore,
    SaveRequest,
    SpaceState,
    _configured,
)
from .errors import Code, ContentError
from .identities import CaptureId, RepositoryId, WorkspaceId
from .object_files import StoreError, private_stat
from .observation import DEFAULT_LIMITS
from .private_schema import APPLICATION_ID, schema_rows
from .private_store import Capture, _workspace_id

__all__ = ["AttachmentEvidence", "AttachmentReader", "Placement", "RecordedPhase"]

MAX_METADATA_BYTES = 64 * 1024 * 1024


class RecordedPhase(StrEnum):
    CLAIM = "ClaimRecorded"
    SEALED = "SealRecorded"
    ACTIVATION = "ActivationRecorded"


@dataclass(frozen=True)
class AttachmentEvidence:
    claim: AttachmentClaim
    seal: AttachmentSeal | None
    phase: RecordedPhase


class _AttachmentMetadata(DetachedStore):
    _compact_restore_observation = False
    _fixed_restore_ignore = False
    _restore_observation_limits = DEFAULT_LIMITS
    _capture_export_limits = DEFAULT_LIMITS
    _seeded_attachment = False
    _peer_history = False
    _governed_history = False

    """Reuse detached logical reads over a bounded, fd-bound SQLite image."""

    profile = attachment_schema.PROFILE
    _marker_prefix = attachment_schema.MARKER
    _allow_initialize = False
    _numbered_recovery = False
    _expected_schema = staticmethod(attachment_schema.expected_schema)

    @staticmethod
    def _latest_recovery_reservation(
        db: sqlite3.Connection, operation: bytes
    ) -> int | None:
        return None

    def __init__(
        self, path: Path, repository: RepositoryId, timeout: float, read_only: bool
    ) -> None:
        if not read_only:
            raise StoreError("InvalidStore", "attachment profile is inspection-only")
        super().__init__(path, repository, timeout, read_only=True)

    def _database_image(self, *, allow_rollback_journal: bool = False) -> bytes:
        self._files.check_binding()
        self._marker()
        self._check_sidecars(read_only=not allow_rollback_journal)
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        with os.fdopen(os.open(DB, flags, dir_fd=self._files.root), "rb") as file:
            fd = file.fileno()
            private_stat(fd, directory=False)
            initial = os.fstat(fd)
            if (
                initial.st_dev,
                initial.st_ino,
            ) != self._binding or initial.st_nlink != 1:
                raise StoreError("InvalidStore", "attachment metadata binding changed")
            if initial.st_size > MAX_METADATA_BYTES:
                raise ContentError(
                    Code.RESOURCE_LIMIT, "attachment metadata image exceeds 64 MiB"
                )
            image = file.read(initial.st_size + 1)
            current = os.fstat(fd)
            member = os.stat(DB, dir_fd=self._files.root, follow_symlinks=False)
            if (
                len(image) != initial.st_size
                or (current.st_size, current.st_mtime_ns, current.st_ctime_ns)
                != (initial.st_size, initial.st_mtime_ns, initial.st_ctime_ns)
                or (member.st_dev, member.st_ino) != self._binding
            ):
                raise StoreError(
                    "RecoveryRequired", "attachment metadata changed during read"
                )
        self._check_sidecars(read_only=not allow_rollback_journal)
        self._marker()
        self._files.check_binding()
        if (
            len(image) < 100
            or image[:16] != b"SQLite format 3\0"
            or image[18:20] != b"\x01\x01"
            or int.from_bytes(image[68:72], "big") != APPLICATION_ID
            or int.from_bytes(image[60:64], "big") != detached_schema.SCHEMA_VERSION
        ):
            raise StoreError("InvalidStore", "unsupported attachment metadata header")
        return image

    def _known_schema(self, rows: tuple[tuple[str, str, str, str], ...]) -> bool:
        return rows == self._expected_schema()

    def _check_profile(self, db: sqlite3.Connection) -> None:
        if not self._known_schema(
            restore_selection_schema.base_schema(tuple(schema_rows(db)))
        ):
            raise StoreError("InvalidStore", "unrecognized attachment metadata schema")
        if db.execute("SELECT * FROM repository").fetchall() != [
            (1, self.repository.raw, self.profile)
        ]:
            raise StoreError(
                "IdentityMismatch", "attachment repository or profile mismatch"
            )

    @contextmanager
    def _inspect_image(
        self,
        *,
        allow_rollback_journal: bool = False,
    ) -> Iterator[sqlite3.Connection]:
        image = self._database_image(allow_rollback_journal=allow_rollback_journal)
        with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
            db.deserialize(image)
            del image
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            _configured(db, read_only=True)
            if db.execute("PRAGMA query_only").fetchone() != (1,):
                raise StoreError("UnsupportedRuntime", "SQLite query-only unavailable")
            self._check_profile(db)
            yield db

    @contextmanager
    def _connected(self, *, read_only: bool) -> Iterator[sqlite3.Connection]:
        if not read_only:
            raise StoreError("InvalidStore", "attachment profile is inspection-only")
        with self._inspect_image() as db:
            yield db

    @contextmanager
    def _connection(self, *, read_only: bool = True) -> Iterator[sqlite3.Connection]:
        # Detached readers and writers hold shared metadata leases. Take the
        # exclusive lease while copying pages so none can alter the image.
        with (
            self._files.locked("metadata-access", exclusive=True, read_only=True),
            self._connected(read_only=read_only) as db,
        ):
            yield db

    def inspect_claim(self, space: WorkspaceId) -> AttachmentEvidence | None:
        _workspace_id(space)
        with self._reader(), self._connection() as db:
            return self._claim_evidence(db, space)

    def _restore_attachment(
        self,
        db: sqlite3.Connection,
        space: WorkspaceId,
        intent: bytes,
        rebind: bytes | None,
    ) -> AttachmentEvidence | None:
        if rebind is not None:
            raise StoreError("InvalidStore", "profile lacks restore rebind authority")
        return self._claim_evidence(db, space)

    def _claim_evidence(
        self,
        db: sqlite3.Connection,
        space: WorkspaceId,
    ) -> AttachmentEvidence | None:
        self._state(db, space)
        row = db.execute(
            """SELECT c.id,c.token,c.request,c.parent,c.leaf,c.stage_parent,c.state,c.wire,
                      s.id,s.root,s.meta,s.marker_key,s.marker,a.seal
               FROM attachment_claim c
               LEFT JOIN attachment_seal s ON s.claim=c.id
               LEFT JOIN attachment_active a ON a.claim=c.id
               WHERE c.space=?""",
            (space.raw,),
        ).fetchone()
        if row is None:
            return None
        identity, token, request, parent, leaf, staging, state, wire = row[:8]
        try:
            claim = AttachmentClaim.from_projection(
                wire,
                identity=identity,
                repository=self.repository,
                workspace=space,
                token=token,
                request=request,
                parent=parent,
                leaf=leaf,
                staging=staging,
                state=state,
                seeded=self._seeded_attachment,
                adoption=self._peer_history,
            )
            seal_id, root, metadata, marker_key, marker, activation = row[8:]
            if seal_id is None:
                if activation is not None:
                    raise StoreError(
                        "InvalidStore", "activation lacks its attachment seal"
                    )
                return AttachmentEvidence(claim, None, RecordedPhase.CLAIM)
            seal = AttachmentSeal.from_projection(
                claim, seal_id, root, metadata, marker_key, marker
            )
        except ContentError as error:
            raise StoreError(
                "InvalidStore", f"invalid attachment projection: {error}"
            ) from error
        if activation is not None and activation != seal.identity.raw:
            raise StoreError("InvalidStore", "activation seal binding mismatch")
        return AttachmentEvidence(
            claim,
            seal,
            RecordedPhase.SEALED if activation is None else RecordedPhase.ACTIVATION,
        )

    def inspect_placement(self, space: WorkspaceId) -> Placement:
        evidence = self.inspect_claim(space)
        if evidence is None:
            return Placement.NO_CLAIM
        if evidence.seal is None:
            return Placement.NO_SEAL
        return _attachment_linux.inspect(
            evidence.claim, evidence.seal, self._protected_directories()
        )

    def _protected_directories(self) -> frozenset[tuple[int, int]]:
        return frozenset(
            (info.st_dev, info.st_ino)
            for fd in (self._files.root, self._files.objects, self._files.locks)
            for info in (os.fstat(fd),)
        )


class AttachmentReader:
    """Historical attachment facts and current placement without write authority."""

    def __init__(self, metadata: _AttachmentMetadata):
        self._metadata = metadata

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _AttachmentMetadata.open(path, repository, timeout=timeout, read_only=True)
        )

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

    def inspect_claim(self, space: WorkspaceId) -> AttachmentEvidence | None:
        return self._metadata.inspect_claim(space)

    def inspect_placement(self, space: WorkspaceId) -> Placement:
        return self._metadata.inspect_placement(space)

    def workspace(self, space: WorkspaceId) -> SpaceState:
        return self._metadata.workspace(space)

    def history(
        self, space: WorkspaceId, *, after: int = -1, limit: int = 1000
    ) -> tuple[Capture, ...]:
        return self._metadata.history(space, after=after, limit=limit)

    def inspect_request(self, space: WorkspaceId, key: bytes) -> SaveRequest | None:
        return self._metadata.inspect_request(space, key)

    def inspect_roots(
        self,
        space: WorkspaceId,
        *,
        after: bytes = b"",
        limit: int = 64,
    ) -> tuple[tuple[bytes, SaveRequest], ...]:
        return self._metadata.inspect_roots(space, after=after, limit=limit)

    def inspect_draft(self, space: WorkspaceId, key: bytes) -> DetachedDraft | None:
        return self._metadata.inspect_draft(space, key)

    def read_snapshot(
        self,
        capture: CaptureId,
        *,
        max_file_bytes: int = 0,
    ) -> dict[tuple[bytes, ...], content.Entry]:
        return self._metadata.read_snapshot(capture, max_file_bytes=max_file_bytes)
