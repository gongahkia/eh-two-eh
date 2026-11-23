"""Record a fresh whole-result Materialized proof under the original copy-out key."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import copy_out_materialized_schema as schema
from .copy_out_applying_store import (
    CopyOutApplyingReader,
    CopyOutApplyingStore,
    PausedCopyOut,
    PublishedCopyOut,
    _ApplyingReaderMetadata,
    _ApplyingWriterMetadata,
    _exact_plan,
    _read_applying,
    _read_publication,
    _request,
)
from .copy_out_plan import CopyOutPlanId
from .copy_out_plan_store import _avoid_recorded_roots
from .copy_out_plan_store import _lookup as _lookup_plan
from .copy_out_publish_native import CopyOutPublisher
from .errors import Code, ContentError
from .identities import RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_stage import load_copy_out_state


@dataclass(frozen=True)
class MaterializedCopyOut:
    published: PublishedCopyOut
    state: SnapshotId
    evidence: bytes


@dataclass(frozen=True)
class PausedCopyOutMaterialization:
    published: PublishedCopyOut


class _MaterializedReaderMetadata(_ApplyingReaderMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)


class _MaterializedWriterMetadata(_ApplyingWriterMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)


def _read_materialized(
    db: sqlite3.Connection, published: PublishedCopyOut
) -> MaterializedCopyOut | PausedCopyOutMaterialization | None:
    recorded = published.applying.prepared.staged.recorded
    row = db.execute(
        "SELECT publication,state,evidence FROM copy_out_materialized WHERE plan=?",
        (recorded.identity.raw,),
    ).fetchone()
    pause = db.execute(
        "SELECT publication FROM copy_out_materialization_pause WHERE plan=?",
        (recorded.identity.raw,),
    ).fetchone()
    if row is not None:
        if (
            pause is not None
            or row[:2] != (published.evidence, recorded.plan.target_state.raw)
            or type(row[2]) is not bytes
            or len(row[2]) != 32
        ):
            raise StoreError(
                "InvalidStore", "Materialized differs from its copy-out publication"
            )
        return MaterializedCopyOut(published, recorded.plan.target_state, row[2])
    if pause is not None:
        if pause != (published.evidence,):
            raise StoreError(
                "InvalidStore", "materialization pause differs from its publication"
            )
        return PausedCopyOutMaterialization(published)
    return None


class CopyOutMaterializedReader(CopyOutApplyingReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _MaterializedReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_copy_out_materialized(
        self, space: WorkspaceId, key: bytes
    ) -> MaterializedCopyOut | PausedCopyOutMaterialization | None:
        """Inspect the historical Materialized receipt or its retained phase pause."""
        return self._copy_out_materialized(space, key, verify=False)

    def verify_copy_out_materialized(
        self, space: WorkspaceId, key: bytes
    ) -> MaterializedCopyOut | PausedCopyOutMaterialization | None:
        """Recheck current placement and State without changing a recorded result."""
        return self._copy_out_materialized(space, key, verify=True)

    def _copy_out_materialized(
        self, space: WorkspaceId, key: bytes, *, verify: bool
    ) -> MaterializedCopyOut | PausedCopyOutMaterialization | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader():
            with metadata._connection() as db:
                metadata._state(db, space)
                recorded = _lookup_plan(metadata, db, space, key)
                applying = None if recorded is None else _read_applying(db, recorded)
                published = (
                    None if applying is None else _read_publication(db, applying)
                )
                if not isinstance(published, PublishedCopyOut):
                    return None
                result = _read_materialized(db, published)
                if verify and isinstance(result, MaterializedCopyOut):
                    _avoid_recorded_roots(
                        db, published.applying.prepared.staged.recorded.plan.parent
                    )
            if verify and isinstance(result, MaterializedCopyOut):
                staged = result.published.applying.prepared.staged
                load_copy_out_state(
                    result.state,
                    metadata._files.read,
                    limits=metadata._capture_export_limits,
                )
                CopyOutPublisher(
                    metadata._files,
                    staged.recorded.plan,
                    staged.claim,
                    limits=metadata._capture_export_limits,
                ).verify_installed(staged.binding, sync=False)
            return result


class CopyOutMaterializedStore(CopyOutApplyingStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _MaterializedWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_MaterializedWriterMetadata.open(path, repository, timeout=timeout))

    def materialize_copy_out(
        self, space: WorkspaceId, *, key: bytes, plan: CopyOutPlanId
    ) -> MaterializedCopyOut:
        """Freshly verify the installed whole State and commit Materialized once."""
        _request(space, key, plan)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                recorded = _exact_plan(_lookup_plan(metadata, db, space, key), plan)
                applying = _read_applying(db, recorded)
                published = (
                    None if applying is None else _read_publication(db, applying)
                )
                if isinstance(published, PausedCopyOut):
                    raise StoreError(
                        published.code,
                        "copy-out publication is paused; explicit Recovery required",
                    )
                if not isinstance(published, PublishedCopyOut):
                    raise ContentError(
                        Code.UNAVAILABLE,
                        "Materialized needs an acknowledged copy-out publication",
                    )
                result = _read_materialized(db, published)
            if result is not None:
                self._seal_replay()
                if isinstance(result, PausedCopyOutMaterialization):
                    raise StoreError(
                        "RecoveryRequired",
                        "copy-out materialization is paused; explicit Recovery required",
                    )
                return result
            staged = published.applying.prepared.staged
            try:
                with metadata._connection() as db:
                    _avoid_recorded_roots(db, recorded.plan.parent)
                load_copy_out_state(
                    recorded.plan.target_state,
                    metadata._files.read,
                    limits=metadata._capture_export_limits,
                )
                evidence = CopyOutPublisher(
                    metadata._files,
                    recorded.plan,
                    staged.claim,
                    limits=metadata._capture_export_limits,
                ).verify_installed(staged.binding, sync=True)
                with metadata._transaction("copy-out-materialized") as db:
                    if (
                        _lookup_plan(metadata, db, space, key) != recorded
                        or _read_applying(db, recorded) != applying
                        or _read_publication(db, published.applying) != published
                        or _read_materialized(db, published) is not None
                    ):
                        raise StoreError(
                            "Stale",
                            "copy-out authority changed before Materialized COMMIT",
                        )
                    _avoid_recorded_roots(db, recorded.plan.parent)
                    db.execute(
                        "INSERT INTO copy_out_materialized VALUES(?,?,?,?)",
                        (
                            plan.raw,
                            published.evidence,
                            recorded.plan.target_state.raw,
                            evidence,
                        ),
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
                    with metadata._transaction("copy-out-materialization-pause") as db:
                        db.execute(
                            "INSERT INTO copy_out_materialization_pause VALUES(?,?)",
                            (plan.raw, published.evidence),
                        )
                except (StoreError, sqlite3.Error, OSError) as pause_error:
                    pause_error.add_note(
                        f"Copy-out materialization was refused: {error}"
                    )
                    raise
                raise StoreError(
                    "RecoveryRequired",
                    "copy-out materialization paused; explicit Recovery required",
                ) from error
            return MaterializedCopyOut(published, recorded.plan.target_state, evidence)
