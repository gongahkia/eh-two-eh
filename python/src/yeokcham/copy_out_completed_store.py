"""Commit the copy-out result and transfer retained inputs to completed ownership."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import copy_out_completed_schema as schema
from .copy_out_applying_store import (
    PublishedCopyOut,
    _exact_plan,
    _read_applying,
    _read_publication,
    _request,
)
from .copy_out_materialized_store import (
    CopyOutMaterializedReader,
    CopyOutMaterializedStore,
    MaterializedCopyOut,
    PausedCopyOutMaterialization,
    _MaterializedReaderMetadata,
    _MaterializedWriterMetadata,
    _read_materialized,
)
from .copy_out_plan import CopyOutPlanId
from .copy_out_plan_store import RecordedCopyOutPlan, _avoid_recorded_roots
from .copy_out_plan_store import _lookup as _lookup_plan
from .copy_out_publish_native import CopyOutPublisher
from .errors import Code, ContentError
from .identities import CaptureId, RepositoryId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_stage import load_copy_out_state


@dataclass(frozen=True)
class CopyOutResult:
    materialized: MaterializedCopyOut

    @property
    def target(self) -> CaptureId:
        return self.materialized.published.applying.prepared.staged.recorded.plan.target

    @property
    def destination(self) -> bytes:
        return self.materialized.published.applying.prepared.staged.recorded.plan.destination


@dataclass(frozen=True)
class PausedCopyOutResult:
    materialized: MaterializedCopyOut


@dataclass(frozen=True)
class CompletedCopyOut:
    result: CopyOutResult

    @property
    def label(self) -> str:
        return "Done"


@dataclass(frozen=True)
class PausedCopyOutCompletion:
    result: CopyOutResult


class _CompletedReaderMetadata(_MaterializedReaderMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)


class _CompletedWriterMetadata(_MaterializedWriterMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)


def _materialized_input(
    db: sqlite3.Connection, recorded: RecordedCopyOutPlan
) -> MaterializedCopyOut | PausedCopyOutMaterialization | None:
    applying = _read_applying(db, recorded)
    published = None if applying is None else _read_publication(db, applying)
    return (
        _read_materialized(db, published)
        if isinstance(published, PublishedCopyOut)
        else None
    )


def _read_result(
    db: sqlite3.Connection, materialized: MaterializedCopyOut
) -> CopyOutResult | PausedCopyOutResult | None:
    plan = materialized.published.applying.prepared.staged.recorded.identity.raw
    result = db.execute(
        "SELECT materialized FROM copy_out_result WHERE plan=?", (plan,)
    ).fetchone()
    pause = db.execute(
        "SELECT materialized FROM copy_out_result_pause WHERE plan=?", (plan,)
    ).fetchone()
    expected = (materialized.evidence,)
    if result is not None:
        if result != expected or pause is not None:
            raise StoreError(
                "InvalidStore", "copy-out result differs from Materialized"
            )
        return CopyOutResult(materialized)
    if pause is not None:
        if pause != expected:
            raise StoreError(
                "InvalidStore", "copy-out result pause differs from Materialized"
            )
        return PausedCopyOutResult(materialized)
    return None


def _root_owner(
    db: sqlite3.Connection, result: CopyOutResult, *, completed: bool
) -> None:
    staged = result.materialized.published.applying.prepared.staged
    recorded = staged.recorded
    operation = staged.claim.operation.raw
    expected = (
        "completed" if completed else "pending",
        operation if completed else recorded.identity.raw,
        operation,
        recorded.identity.raw,
        recorded.plan.target.workspace.raw,
        recorded.key,
        result.materialized.state.raw,
    )
    rows = db.execute(
        "SELECT owner_kind,owner,operation,plan,space,key,root FROM copy_out_root_pin WHERE plan=?",
        (recorded.identity.raw,),
    ).fetchall()
    if rows != [expected]:
        raise StoreError("InvalidStore", "copy-out lacks its exact retained root owner")


def _read_completed(
    db: sqlite3.Connection, result: CopyOutResult
) -> CompletedCopyOut | PausedCopyOutCompletion | None:
    staged = result.materialized.published.applying.prepared.staged
    plan = staged.recorded.identity.raw
    row = db.execute(
        "SELECT materialized,operation,token,state FROM copy_out_completed WHERE plan=?",
        (plan,),
    ).fetchone()
    pause = db.execute(
        "SELECT materialized FROM copy_out_completion_pause WHERE plan=?", (plan,)
    ).fetchone()
    if row is not None:
        if pause is not None or row != (
            result.materialized.evidence,
            staged.claim.operation.raw,
            staged.claim.token.raw,
            result.materialized.state.raw,
        ):
            raise StoreError(
                "InvalidStore",
                "copy-out completion differs from its result and retained inputs",
            )
        _root_owner(db, result, completed=True)
        return CompletedCopyOut(result)
    if pause is not None:
        if pause != (result.materialized.evidence,):
            raise StoreError(
                "InvalidStore", "copy-out completion pause differs from its result"
            )
        return PausedCopyOutCompletion(result)
    return None


class CopyOutCompletedReader(CopyOutMaterializedReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _CompletedReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def _inspect_copy_out_completion(
        self, space: WorkspaceId, key: bytes
    ) -> tuple[
        CopyOutResult | PausedCopyOutResult | None,
        CompletedCopyOut | PausedCopyOutCompletion | None,
    ]:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            metadata._state(db, space)
            recorded = _lookup_plan(metadata, db, space, key)
            materialized = (
                None if recorded is None else _materialized_input(db, recorded)
            )
            if not isinstance(materialized, MaterializedCopyOut):
                return None, None
            result = _read_result(db, materialized)
            return result, _read_completed(db, result) if isinstance(
                result, CopyOutResult
            ) else None

    def inspect_copy_out_result(
        self, space: WorkspaceId, key: bytes
    ) -> CopyOutResult | PausedCopyOutResult | None:
        """Read the exact historical result without claiming today's output placement."""
        return self._inspect_copy_out_completion(space, key)[0]

    def inspect_copy_out_completed(
        self, space: WorkspaceId, key: bytes
    ) -> CompletedCopyOut | PausedCopyOutCompletion | None:
        """Read terminal retention or a completion pause under the original key."""
        return self._inspect_copy_out_completion(space, key)[1]


class CopyOutCompletedStore(CopyOutMaterializedStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _CompletedWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_CompletedWriterMetadata.open(path, repository, timeout=timeout))

    def commit_copy_out(
        self, space: WorkspaceId, *, key: bytes, plan: CopyOutPlanId
    ) -> CopyOutResult:
        """Commit the exact Materialized result without rewriting later output work."""
        _request(space, key, plan)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                recorded = _exact_plan(_lookup_plan(metadata, db, space, key), plan)
                materialized = _materialized_input(db, recorded)
                if isinstance(materialized, PausedCopyOutMaterialization):
                    raise StoreError(
                        "RecoveryRequired",
                        "copy-out materialization is paused; explicit Recovery required",
                    )
                if not isinstance(materialized, MaterializedCopyOut):
                    raise ContentError(
                        Code.UNAVAILABLE, "copy-out result needs Materialized"
                    )
                result = _read_result(db, materialized)
            if result is not None:
                self._seal_replay()
                if isinstance(result, PausedCopyOutResult):
                    raise StoreError(
                        "RecoveryRequired",
                        "copy-out result is paused; explicit Recovery required",
                    )
                return result
            result = CopyOutResult(materialized)
            try:
                with metadata._connection() as db:
                    _avoid_recorded_roots(db, recorded.plan.parent)
                load_copy_out_state(
                    materialized.state,
                    metadata._files.read,
                    limits=metadata._capture_export_limits,
                )
                staged = materialized.published.applying.prepared.staged
                CopyOutPublisher(
                    metadata._files,
                    recorded.plan,
                    staged.claim,
                    limits=metadata._capture_export_limits,
                ).verify_placement(staged.binding)
                metadata._event("copy-out-result-inputs-verified")
                with metadata._transaction("copy-out-result") as db:
                    if (
                        _lookup_plan(metadata, db, space, key) != recorded
                        or _materialized_input(db, recorded) != materialized
                        or _read_result(db, materialized) is not None
                    ):
                        raise StoreError(
                            "Stale", "copy-out context changed before result COMMIT"
                        )
                    _root_owner(db, result, completed=False)
                    _avoid_recorded_roots(db, recorded.plan.parent)
                    db.execute(
                        "INSERT INTO copy_out_result VALUES(?,?)",
                        (plan.raw, materialized.evidence),
                    )
            except (StoreError, ContentError) as error:
                if isinstance(error, StoreError) and error.code in (
                    "UncertainCommit",
                    "StorageFull",
                    "StorageIO",
                    "Busy",
                ):
                    raise
                try:
                    with metadata._transaction("copy-out-result-pause") as db:
                        db.execute(
                            "INSERT INTO copy_out_result_pause VALUES(?,?)",
                            (plan.raw, materialized.evidence),
                        )
                except (StoreError, sqlite3.Error, OSError) as pause_error:
                    pause_error.add_note(f"Copy-out result was refused: {error}")
                    raise
                raise StoreError(
                    "RecoveryRequired",
                    "copy-out result paused; explicit Recovery required",
                ) from error
            return result

    def complete_copy_out(
        self, space: WorkspaceId, *, key: bytes, plan: CopyOutPlanId
    ) -> CompletedCopyOut:
        """Verify retained content and atomically transfer pins to completed ownership."""
        _request(space, key, plan)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                recorded = _exact_plan(_lookup_plan(metadata, db, space, key), plan)
                materialized = _materialized_input(db, recorded)
                result = (
                    _read_result(db, materialized)
                    if isinstance(materialized, MaterializedCopyOut)
                    else None
                )
                if isinstance(result, PausedCopyOutResult):
                    raise StoreError(
                        "RecoveryRequired",
                        "copy-out result is paused; explicit Recovery required",
                    )
                if not isinstance(result, CopyOutResult):
                    raise ContentError(
                        Code.UNAVAILABLE, "copy-out completion needs a durable result"
                    )
                completed = _read_completed(db, result)
            if completed is not None:
                self._seal_replay()
                if isinstance(completed, PausedCopyOutCompletion):
                    raise StoreError(
                        "RecoveryRequired",
                        "copy-out completion is paused; explicit Recovery required",
                    )
                return completed
            staged = result.materialized.published.applying.prepared.staged
            try:
                load_copy_out_state(
                    result.materialized.state,
                    metadata._files.read,
                    limits=metadata._capture_export_limits,
                )
                metadata._event("copy-out-completion-inputs-verified")
                with metadata._transaction("copy-out-completed") as db:
                    if (
                        _lookup_plan(metadata, db, space, key) != recorded
                        or _materialized_input(db, recorded) != materialized
                        or _read_result(db, result.materialized) != result
                        or _read_completed(db, result) is not None
                    ):
                        raise StoreError(
                            "Stale", "copy-out context changed before retention COMMIT"
                        )
                    _root_owner(db, result, completed=False)
                    db.execute(
                        "INSERT INTO copy_out_completed VALUES(?,?,?,?,?)",
                        (
                            plan.raw,
                            result.materialized.evidence,
                            staged.claim.operation.raw,
                            staged.claim.token.raw,
                            result.materialized.state.raw,
                        ),
                    )
                    _root_owner(db, result, completed=True)
            except (StoreError, ContentError) as error:
                if isinstance(error, StoreError) and error.code in (
                    "UncertainCommit",
                    "StorageFull",
                    "StorageIO",
                    "Busy",
                ):
                    raise
                try:
                    with metadata._transaction("copy-out-completion-pause") as db:
                        db.execute(
                            "INSERT INTO copy_out_completion_pause VALUES(?,?)",
                            (plan.raw, result.materialized.evidence),
                        )
                except (StoreError, sqlite3.Error, OSError) as pause_error:
                    pause_error.add_note(
                        f"Copy-out retention transfer was refused: {error}"
                    )
                    raise
                raise StoreError(
                    "RecoveryRequired",
                    "copy-out completion paused; explicit Recovery required",
                ) from error
            return CompletedCopyOut(result)
