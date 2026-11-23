"""Remove the verified locator after Done, with original-key replay."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import copy_out_cleanup_schema as schema
from .copy_out_applying_store import _exact_plan, _request
from .copy_out_cleanup_native import CopyOutCleaner
from .copy_out_completed_store import (
    CompletedCopyOut,
    CopyOutCompletedReader,
    CopyOutCompletedStore,
    CopyOutResult,
    _CompletedReaderMetadata,
    _CompletedWriterMetadata,
    _materialized_input,
    _read_completed,
    _read_result,
)
from .copy_out_materialized_store import MaterializedCopyOut
from .copy_out_plan import CopyOutPlan, CopyOutPlanId
from .copy_out_plan_store import RecordedCopyOutPlan, _avoid_recorded_roots
from .copy_out_plan_store import _lookup as _lookup_plan
from .errors import Code, ContentError
from .identities import RepositoryId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id


@dataclass(frozen=True)
class CleanedCopyOut:
    completed: CompletedCopyOut


@dataclass(frozen=True)
class DeferredCopyOutCleanup:
    completed: CompletedCopyOut
    reason: str


class _CleanupReaderMetadata(_CompletedReaderMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)


class _CleanupWriterMetadata(_CompletedWriterMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)


def _completed_input(
    db: sqlite3.Connection, recorded: RecordedCopyOutPlan
) -> CompletedCopyOut | None:
    materialized = _materialized_input(db, recorded)
    if not isinstance(materialized, MaterializedCopyOut):
        return None
    result = _read_result(db, materialized)
    if not isinstance(result, CopyOutResult):
        return None
    completed = _read_completed(db, result)
    return completed if isinstance(completed, CompletedCopyOut) else None


def _read_cleanup(
    db: sqlite3.Connection, completed: CompletedCopyOut
) -> CleanedCopyOut | None:
    staged = completed.result.materialized.published.applying.prepared.staged
    row = db.execute(
        "SELECT token FROM copy_out_cleanup WHERE plan=?",
        (staged.recorded.identity.raw,),
    ).fetchone()
    if row is None:
        return None
    if row != (staged.claim.token.raw,):
        raise StoreError("InvalidStore", "cleanup differs from its completed attempt")
    return CleanedCopyOut(completed)


class CopyOutCleanupReader(CopyOutCompletedReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _CleanupReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_copy_out_cleanup(
        self, space: WorkspaceId, key: bytes
    ) -> CleanedCopyOut | None:
        """Read historical cleanup without inspecting the output or retained locator."""
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            metadata._state(db, space)
            recorded = _lookup_plan(metadata, db, space, key)
            done = None if recorded is None else _completed_input(db, recorded)
            return None if done is None else _read_cleanup(db, done)


class CopyOutCleanupStore(CopyOutCompletedStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_CleanupWriterMetadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_CleanupWriterMetadata.open(path, repository, timeout=timeout))

    def _copy_out_cleanup_plan(
        self, db: sqlite3.Connection, recorded: RecordedCopyOutPlan
    ) -> CopyOutPlan:
        return recorded.plan

    def clean_copy_out(
        self, space: WorkspaceId, *, key: bytes, plan: CopyOutPlanId
    ) -> CleanedCopyOut | DeferredCopyOutCleanup:
        """Retain the exact owned locator privately or report deferred cleanup."""
        _request(space, key, plan)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                recorded = _exact_plan(_lookup_plan(metadata, db, space, key), plan)
                done = _completed_input(db, recorded)
                if done is None:
                    raise ContentError(Code.UNAVAILABLE, "copy-out cleanup needs Done")
                cleaned = _read_cleanup(db, done)
                placement = self._copy_out_cleanup_plan(db, recorded)
            # A visible receipt may have outlived a failed final directory sync.
            self._seal_replay()
            if cleaned is not None:
                return cleaned

            staged = done.result.materialized.published.applying.prepared.staged
            try:
                with metadata._connection() as db:
                    _avoid_recorded_roots(db, placement.parent)
                CopyOutCleaner(
                    metadata._files,
                    placement,
                    staged.claim,
                    limits=metadata._capture_export_limits,
                ).clean(staged.binding)
            except StoreError as error:
                return DeferredCopyOutCleanup(done, str(error))
            with metadata._transaction("copy-out-cleanup") as db:
                if (
                    _lookup_plan(metadata, db, space, key) != recorded
                    or _completed_input(db, recorded) != done
                    or _read_cleanup(db, done) is not None
                    or self._copy_out_cleanup_plan(db, recorded) != placement
                ):
                    raise StoreError("Stale", "copy-out cleanup authority changed")
                db.execute(
                    "INSERT INTO copy_out_cleanup VALUES(?,?)",
                    (plan.raw, staged.claim.token.raw),
                )
            return CleanedCopyOut(done)
