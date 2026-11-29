"""Hold the completed backup image and exact Save roots across archive retries."""

import hashlib
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import archive_workflow_schema as schema
from . import content
from .archive_coverage import (
    ArchivedSave,
    ArchiveHistory,
    CiphertextId,
    MetadataDigest,
    VerifiedHistoryCoverage,
    _collect_objects,
    _managed_roots,
)
from .archive_crypto import AccountId, ArchiveBlobKind, ArchiveEpochId, ArchiveScope
from .archive_receipt import ArchiveCompletion, verify_completed_history_coverage
from .errors import Code, require
from .identities import (
    CaptureId,
    ContentId,
    RepositoryId,
    SnapshotId,
    StoredObjectId,
    WorkspaceId,
)
from .object_files import StoreError
from .private_store import _key
from .reference_workflow_store import ReferenceWorkflowStore
from .reference_workflow_store import _Metadata as _ReferenceMetadata

_IMAGE_LIMIT = 8 * 1024 * 1024


class _Metadata(_ReferenceMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)


@dataclass(frozen=True)
class PreparedArchive:
    generation: int
    scope: ArchiveScope
    image: ContentId
    history: ArchiveHistory
    receipt_key: bytes


def _saved_rows(db: sqlite3.Connection) -> tuple[ArchivedSave, ...]:
    rows = db.execute(
        "SELECT space,seq,snapshot FROM save ORDER BY space,seq LIMIT 4097"
    ).fetchall()
    require(len(rows) <= 4096, Code.RESOURCE_LIMIT, "archive Save count")
    return tuple(
        ArchivedSave(CaptureId(WorkspaceId(space), seq), SnapshotId(snapshot))
        for space, seq, snapshot in rows
    )


def _load(
    db: sqlite3.Connection, repository: RepositoryId, key: bytes
) -> PreparedArchive | None:
    row = db.execute(
        """
        SELECT generation,account,epoch,image,digest,receipt_key,saves
          FROM archive_request WHERE key=?
    """,
        (key,),
    ).fetchone()
    if row is None:
        return None
    generation, account, epoch, image, digest, receipt_key, count = row
    pins = db.execute(
        """
        SELECT space,seq,snapshot FROM archive_save_pin WHERE generation=?
         ORDER BY space,seq LIMIT 4097
    """,
        (generation,),
    ).fetchall()
    if len(pins) != count:
        raise StoreError("InvalidStore", "archive history pin count differs")
    return PreparedArchive(
        generation,
        ArchiveScope(
            AccountId(account),
            repository,
            ArchiveEpochId(epoch),
            ArchiveBlobKind.MANIFEST,
        ),
        ContentId(image),
        ArchiveHistory(
            MetadataDigest(digest),
            tuple(
                ArchivedSave(CaptureId(WorkspaceId(space), seq), SnapshotId(snapshot))
                for space, seq, snapshot in pins
            ),
        ),
        receipt_key,
    )


class ArchiveWorkflowStore(ReferenceWorkflowStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_Metadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_Metadata.open(path, repository, timeout=timeout))

    def prepare_archive(
        self, key: bytes, scope: ArchiveScope, receipt_key: bytes
    ) -> PreparedArchive:
        _key(key)
        store = self._metadata
        require(
            type(scope) is ArchiveScope
            and scope.repository == store.repository
            and scope.kind is ArchiveBlobKind.MANIFEST
            and type(scope.account) is AccountId
            and type(scope.epoch) is ArchiveEpochId
            and type(receipt_key) is bytes
            and len(receipt_key) == 32,
            Code.INVALID_CONTENT,
            "exact local archive scope and receipt key required",
        )

        def replay(prior: PreparedArchive) -> PreparedArchive:
            if (prior.scope, prior.receipt_key) != (scope, receipt_key):
                raise StoreError("RequestMismatch", "original archive key differs")
            store._seal()
            return prior

        with store._reader():
            with closing(sqlite3.connect(":memory:", autocommit=True)) as destination:
                with store._connection(read_only=False) as source:
                    prior = _load(source, store.repository, key)
                    if prior is not None:
                        return replay(prior)
                    # Bound the destination allocation before SQLite copies any pages.
                    page_count = source.execute("PRAGMA page_count").fetchone()[0]
                    page_size = source.execute("PRAGMA page_size").fetchone()[0]
                    require(
                        page_count * page_size <= _IMAGE_LIMIT,
                        Code.RESOURCE_LIMIT,
                        "completed archive metadata exceeds the envelope budget",
                    )
                    source.backup(destination)
                saves = _saved_rows(destination)
                image = destination.serialize()
            store._event("archive-image-copied")
            require(
                len(image) <= _IMAGE_LIMIT,
                Code.RESOURCE_LIMIT,
                "archive metadata byte limit",
            )
            for snapshot in {save.state for save in saves}:
                store._verify(snapshot)

            def put(identity: StoredObjectId, raw: bytes) -> None:
                if not store._files.sync_existing(identity, raw):
                    store._files.put(identity, len(raw), iter((raw,)))

            body = content.write_content((image,), put, expected_size=len(image))
            digest = MetadataDigest(hashlib.sha256(image).digest())
            with store._transaction("archive-prepare") as db:
                prior = _load(db, store.repository, key)
                if prior is not None:
                    return replay(prior)
                generation = db.execute(
                    "SELECT coalesce(max(generation)+1,0) FROM archive_request"
                ).fetchone()[0]
                db.execute(
                    "INSERT INTO archive_request VALUES(?,?,?,?,?,?,?,?)",
                    (
                        generation,
                        key,
                        scope.account.raw,
                        scope.epoch.raw,
                        receipt_key,
                        body.raw,
                        digest.raw,
                        len(saves),
                    ),
                )
                db.executemany(
                    "INSERT INTO archive_save_pin VALUES(?,?,?,?)",
                    [
                        (
                            generation,
                            entry.capture.workspace.raw,
                            entry.capture.sequence,
                            entry.state.raw,
                        )
                        for entry in saves
                    ],
                )
            return PreparedArchive(
                generation, scope, body, ArchiveHistory(digest, saves), receipt_key
            )

    def read_archive_image(self, key: bytes) -> bytes:
        _key(key)
        store = self._metadata
        with store._reader():
            with store._connection(read_only=False) as db:
                prior = _load(db, store.repository, key)
            require(prior is not None, Code.UNAVAILABLE, "archive request is missing")
            assert prior is not None
            data = (
                content.Verifier(store._files.read)
                .content(prior.image, max_bytes=_IMAGE_LIMIT)
                .data
            )
            require(
                data is not None
                and hashlib.sha256(data).digest() == prior.history.metadata_digest.raw,
                Code.INTEGRITY,
                "pinned archive image differs",
            )
            assert data is not None
            return data

    def read_archive_objects(self, key: bytes) -> dict[StoredObjectId, bytes]:
        """Collect the exact retained closure of the pinned image for manifest v2."""
        _key(key)
        store = self._metadata
        with store._reader():
            with store._connection() as db:
                prior = _load(db, store.repository, key)
            require(prior is not None, Code.UNAVAILABLE, "archive request is missing")
            assert prior is not None
            image = self.read_archive_image(key)
            return _collect_objects(
                _managed_roots(image, store.repository, prior.history),
                store._files.read,
            )

    def begin_archive_upload(
        self, key: bytes, manifest: CiphertextId
    ) -> ArchiveCompletion:
        _key(key)
        if type(manifest) is not CiphertextId:
            raise TypeError("exact encrypted archive manifest required")
        store = self._metadata
        with store._reader(), store._transaction("archive-upload") as db:
            prior = _load(db, store.repository, key)
            require(prior is not None, Code.UNAVAILABLE, "archive request is missing")
            assert prior is not None
            row = db.execute(
                "SELECT manifest FROM archive_upload WHERE generation=?",
                (prior.generation,),
            ).fetchone()
            if row is None:
                db.execute(
                    "INSERT INTO archive_upload VALUES(?,?)",
                    (prior.generation, manifest.raw),
                )
            elif row != (manifest.raw,):
                raise StoreError("RequestMismatch", "original archive manifest differs")
            return ArchiveCompletion(prior.scope, prior.generation, manifest)

    def complete_archive(
        self,
        key: bytes,
        *,
        signature: bytes,
        epoch_key: bytes,
        encrypted_manifest: bytes,
        read: Callable[[CiphertextId], bytes | None],
    ) -> VerifiedHistoryCoverage:
        _key(key)
        store = self._metadata
        with store._reader():
            with store._connection(read_only=False) as db:
                prior = _load(db, store.repository, key)
                require(
                    prior is not None, Code.UNAVAILABLE, "archive request is missing"
                )
                assert prior is not None
                row = db.execute(
                    """
                    SELECT u.manifest,r.signature,r.objects FROM archive_upload u
                    LEFT JOIN archive_receipt r USING(generation) WHERE generation=?
                """,
                    (prior.generation,),
                ).fetchone()
                require(
                    row is not None,
                    Code.UNAVAILABLE,
                    "archive manifest has no durable upload",
                )
                assert row is not None
            manifest = CiphertextId(row[0])
            if row[1] is not None:
                if row[1] != signature:
                    raise StoreError(
                        "RequestMismatch", "original archive receipt differs"
                    )
                store._seal()
                return VerifiedHistoryCoverage(manifest, prior.history, row[2])
            verified = verify_completed_history_coverage(
                expected_completion=ArchiveCompletion(
                    prior.scope, prior.generation, manifest
                ),
                trusted_receipt_key=prior.receipt_key,
                signature=signature,
                key=epoch_key,
                expected=prior.history,
                encrypted_manifest=encrypted_manifest,
                read=read,
            )
            with store._transaction("archive-complete") as db:
                existing = db.execute(
                    "SELECT signature,objects FROM archive_receipt WHERE generation=?",
                    (prior.generation,),
                ).fetchone()
                if existing is None:
                    db.execute(
                        "INSERT INTO archive_receipt VALUES(?,?,?)",
                        (prior.generation, signature, verified.objects),
                    )
                elif existing != (signature, verified.objects):
                    raise StoreError(
                        "RequestMismatch", "archive receipt changed during readback"
                    )
            return verified
