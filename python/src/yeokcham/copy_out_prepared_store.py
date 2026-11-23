"""Record Prepared for an exact private copy-out stage without publication."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import copy_out_prepared_schema as schema
from .copy_out_plan import CopyOutPlanId
from .copy_out_plan_store import RecordedCopyOutPlan, _avoid_recorded_roots
from .copy_out_plan_store import _lookup as _lookup_plan
from .copy_out_stage_native import PrivateCopyOutStage
from .copy_out_stage_store import (
    CopyOutStageReader,
    CopyOutStageStore,
    StagedCopyOut,
    _check_destination,
    _read_stage,
    _StageReaderMetadata,
    _StageWriterMetadata,
)
from .errors import Code, ContentError
from .identities import RepositoryId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_stage import load_copy_out_state


@dataclass(frozen=True)
class PreparedCopyOut:
    staged: StagedCopyOut


class _PreparedReaderMetadata(_StageReaderMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)


class _PreparedWriterMetadata(_StageWriterMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)


def _read_prepared(
    db: sqlite3.Connection, recorded: RecordedCopyOutPlan
) -> PreparedCopyOut | None:
    row = db.execute(
        "SELECT operation,token,evidence FROM copy_out_prepared WHERE plan=?",
        (recorded.identity.raw,),
    ).fetchone()
    if row is None:
        return None
    staged = _read_stage(db, recorded)
    if staged is None or row != (
        staged.claim.operation.raw,
        staged.claim.token.raw,
        staged.evidence,
    ):
        raise StoreError(
            "InvalidStore", "Prepared differs from its sealed copy-out stage"
        )
    return PreparedCopyOut(staged)


class CopyOutPreparedReader(CopyOutStageReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _PreparedReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_copy_out_prepared(
        self, space: WorkspaceId, key: bytes
    ) -> PreparedCopyOut | None:
        """Read the historical Prepared receipt without resampling the filesystem."""
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            metadata._state(db, space)
            recorded = _lookup_plan(metadata, db, space, key)
            return None if recorded is None else _read_prepared(db, recorded)


class CopyOutPreparedStore(CopyOutStageStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _PreparedWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_PreparedWriterMetadata.open(path, repository, timeout=timeout))

    def prepare_copy_out(
        self, space: WorkspaceId, *, key: bytes, plan: CopyOutPlanId
    ) -> PreparedCopyOut:
        """Requalify the sealed stage and absent destination, or replay Prepared."""
        _workspace_id(space)
        _key(key)
        if type(plan) is not CopyOutPlanId:
            raise TypeError("exact CopyOutPlanId required")
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                recorded = _lookup_plan(metadata, db, space, key)
                if recorded is None:
                    raise ContentError(
                        Code.UNAVAILABLE, "copy-out Plan not found for original key"
                    )
                if recorded.identity != plan:
                    raise StoreError(
                        "RequestMismatch",
                        "original key identifies a different copy-out Plan",
                    )
                prepared = _read_prepared(db, recorded)
                staged = _read_stage(db, recorded)
            if prepared is not None:
                self._seal_replay()
                return prepared
            if staged is None:
                raise ContentError(
                    Code.UNAVAILABLE, "copy-out Plan needs a sealed stage"
                )

            _check_destination(metadata, recorded)
            load_copy_out_state(
                recorded.plan.target_state,
                metadata._files.read,
                limits=metadata._capture_export_limits,
            )
            private = PrivateCopyOutStage(
                metadata._files,
                recorded.plan,
                staged.claim,
                limits=metadata._capture_export_limits,
            )
            if private.verify(staged.binding, sync=True) != staged.evidence:
                raise StoreError(
                    "RecoveryRequired", "sealed copy-out stage inventory changed"
                )
            _check_destination(metadata, recorded)
            with metadata._transaction("copy-out-prepared") as db:
                if (
                    _lookup_plan(metadata, db, space, key) != recorded
                    or _read_stage(db, recorded) != staged
                ):
                    raise StoreError(
                        "Stale", "copy-out context changed before Prepared COMMIT"
                    )
                _avoid_recorded_roots(db, recorded.plan.parent)
                db.execute(
                    "INSERT INTO copy_out_prepared VALUES(?,?,?,?)",
                    (
                        plan.raw,
                        staged.claim.operation.raw,
                        staged.claim.token.raw,
                        staged.evidence,
                    ),
                )
            return PreparedCopyOut(staged)
