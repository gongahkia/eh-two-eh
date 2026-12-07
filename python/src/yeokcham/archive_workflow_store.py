"""Hold the completed backup image and exact Save roots across archive retries."""

import hashlib
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self

from . import archive_lifecycle, archive_limits, archive_range, content
from . import archive_workflow_schema as schema
from .archive_coverage import (
    ArchiveBase,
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
from .errors import Code, ContentError, require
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

_IMAGE_LIMIT = archive_limits.IMAGE_BYTES


class _Metadata(_ReferenceMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)

    def _known_schema(self, rows: tuple[tuple[str, str, str, str], ...]) -> bool:
        return super()._known_schema(schema.base_schema(rows))


def _extend_archive_tables(db: sqlite3.Connection) -> None:
    # Rebuild the four related tables in foreign-key order, preserving every row.
    tables = (
        "archive_request",
        "archive_save_pin",
        "archive_upload",
        "archive_receipt",
    )
    definitions = {
        name: sql
        for name, sql in db.execute(
            "SELECT name,sql FROM sqlite_schema WHERE name LIKE 'archive_%'"
        )
    }
    request = definitions["archive_request"]
    if request == schema.segmented_row("archive_request", request):
        return
    for table in reversed(tables):
        db.execute(f"CREATE TEMP TABLE saved_{table} AS SELECT * FROM {table}")
        db.execute(f"DROP TABLE {table}")
    for table in tables:
        db.execute(schema.segmented_row(table, definitions[table]))
        db.execute(f"INSERT INTO {table} SELECT * FROM saved_{table}")
        db.execute(f"DROP TABLE temp.saved_{table}")
        for operation in ("update", "delete"):
            db.execute(definitions[f"{table}_no_{operation}"])
    require(
        db.execute("PRAGMA foreign_key_check").fetchone() is None,
        Code.INTEGRITY,
        "archive table migration changed a reference",
    )


@dataclass(frozen=True)
class PreparedArchive:
    generation: int
    scope: ArchiveScope
    image: ContentId
    history: ArchiveHistory
    receipt_key: bytes


def _saved_rows(db: sqlite3.Connection) -> tuple[ArchivedSave, ...]:
    rows = db.execute(
        "SELECT space,seq,snapshot FROM save ORDER BY space,seq LIMIT ?",
        (archive_limits.SAVES + 1,),
    ).fetchall()
    require(
        len(rows) <= archive_limits.SAVES,
        Code.RESOURCE_LIMIT,
        f"Retained history exceeds the {archive_limits.SAVES:,}-Save archive limit. "
        "An incremental archive uses the same limit.",
    )
    return tuple(
        ArchivedSave(CaptureId(WorkspaceId(space), seq), SnapshotId(snapshot))
        for space, seq, snapshot in rows
    )


def saved_range(
    db: sqlite3.Connection, selection: archive_range.SaveRange
) -> tuple[ArchivedSave, ...]:
    rows = tuple(
        ArchivedSave(CaptureId(selection.space, seq), SnapshotId(raw))
        for seq, raw in db.execute(
            "SELECT seq,snapshot FROM save WHERE space=? AND seq BETWEEN ? AND ? ORDER BY seq",
            (selection.space.raw, selection.first, selection.last),
        )
    )
    require(
        len(rows) == selection.last - selection.first + 1,
        Code.UNAVAILABLE,
        "One or more requested Saves are absent from this Space. Check history.",
    )
    return rows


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
         ORDER BY space,seq LIMIT ?
    """,
        (generation, archive_limits.SAVES + 1),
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
        self,
        key: bytes,
        scope: ArchiveScope,
        receipt_key: bytes,
        *,
        base_manifest: CiphertextId | None = None,
        selection: archive_range.SaveRange | None = None,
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
        range_metadata = (
            None if selection is None else selection.encode(store.repository)
        )
        if range_metadata is not None:
            require(
                base_manifest is None,
                Code.INVALID_CONTENT,
                "A Save range is standalone. Omit the backup base.",
            )
            scope = replace(
                scope,
                epoch=ArchiveEpochId(
                    hashlib.sha256(
                        b"yeokcham/archive/range-epoch/v1\0"
                        + scope.epoch.raw
                        + range_metadata
                    ).digest()
                ),
            )
        base_id = None if base_manifest is None else base_manifest.raw

        def live_base(db: sqlite3.Connection) -> int | None:
            if base_id is None:
                return None
            found = db.execute(
                f"""SELECT r.generation FROM archive_request r
                    JOIN archive_upload u USING(generation)
                    JOIN {archive_lifecycle.active_receipts(db)} c USING(generation)
                    WHERE u.manifest=? AND r.receipt_key=? AND r.account=?""",
                (base_id, receipt_key, scope.account.raw),
            ).fetchone()
            if found is None:
                raise ContentError(
                    Code.UNAVAILABLE,
                    "Backup base needs an active verified receipt in this Store. "
                    "Use a full archive verified here with the same receipt key.",
                )
            generation = int(found[0])
            archive_lifecycle.check_dependency(db, generation, None)
            return generation

        def replay(db: sqlite3.Connection, prior: PreparedArchive) -> PreparedArchive:
            if (prior.scope, prior.receipt_key) != (scope, receipt_key):
                raise StoreError("RequestMismatch", "original archive key differs")
            archive_lifecycle.require_active(db, prior.generation)
            archive_lifecycle.check_dependency(db, prior.generation, base_id)
            store._seal()
            return prior

        with store._reader():
            with (
                closing(sqlite3.connect(":memory:", autocommit=True)) as destination,
                store._connection(read_only=False) as source,
            ):
                covered: set[SnapshotId] = set()
                base = live_base(source)
                if base is not None:
                    covered = {
                        SnapshotId(raw)
                        for (raw,) in source.execute(
                            "SELECT snapshot FROM archive_save_pin WHERE generation=?",
                            (base,),
                        )
                    }
                prior = _load(source, store.repository, key)
                if prior is not None:
                    return replay(source, prior)
                if selection is not None:
                    assert range_metadata is not None
                    saves = saved_range(source, selection)
                    image = range_metadata
                else:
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
            for snapshot in {save.state for save in saves} - covered:
                store._verify(snapshot)

            def put(identity: StoredObjectId, raw: bytes) -> None:
                if not store._files.sync_existing(identity, raw):
                    store._files.put(identity, len(raw), iter((raw,)))

            body = content.write_content((image,), put, expected_size=len(image))
            digest = MetadataDigest(hashlib.sha256(image).digest())
            with store._transaction("archive-prepare") as db:
                live_base(db)
                prior = _load(db, store.repository, key)
                if prior is not None:
                    return replay(db, prior)
                if len(saves) > archive_limits.LEGACY_SAVES:
                    _extend_archive_tables(db)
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
                archive_lifecycle.remember_dependency(db, generation, base_id)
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
            archive_lifecycle.require_active(db, prior.generation)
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
        recheck: bool = False,
        base: ArchiveBase | None = None,
    ) -> VerifiedHistoryCoverage:
        _key(key)
        store = self._metadata
        base_id = None if base is None else base.manifest.raw
        with store._reader():
            with store._connection(read_only=False) as db:
                prior = _load(db, store.repository, key)
                require(
                    prior is not None, Code.UNAVAILABLE, "archive request is missing"
                )
                assert prior is not None
                archive_lifecycle.require_active(db, prior.generation)
                archive_lifecycle.check_dependency(db, prior.generation, base_id)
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
                if not recheck:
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
                base=base,
            )
            with store._transaction("archive-complete") as db:
                archive_lifecycle.require_active(db, prior.generation)
                existing = db.execute(
                    "SELECT signature,objects FROM archive_receipt WHERE generation=?",
                    (prior.generation,),
                ).fetchone()
                if existing is None:
                    if verified.objects > archive_limits.LEGACY_OBJECTS:
                        _extend_archive_tables(db)
                    db.execute(
                        "INSERT INTO archive_receipt VALUES(?,?,?)",
                        (prior.generation, signature, verified.objects),
                    )
                elif existing != (signature, verified.objects):
                    raise StoreError(
                        "RequestMismatch", "archive receipt changed during readback"
                    )
                archive_lifecycle.remember_dependency(db, prior.generation, base_id)
            return verified
