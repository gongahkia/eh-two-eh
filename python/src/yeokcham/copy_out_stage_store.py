"""Stage an exact retained Save under the original copy-out Plan and key."""

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import copy_out_stage_schema as schema
from .attachment_reader import _AttachmentMetadata
from .copy_out_plan import CopyOutPlanId
from .copy_out_plan_store import (
    CopyOutPlanReader,
    CopyOutPlanStore,
    RecordedCopyOutPlan,
    _avoid_recorded_roots,
    _CopyOutReaderMetadata,
    _CopyOutWriterMetadata,
    _survey_destination,
)
from .copy_out_plan_store import (
    _lookup as _lookup_plan,
)
from .copy_out_stage_control import (
    CopyOutClaim,
    CopyOutClaimToken,
    CopyOutOperationId,
    CopyOutStageBinding,
)
from .copy_out_stage_native import PrivateCopyOutStage
from .errors import Code, ContentError
from .identities import RepositoryId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_stage import load_copy_out_state


@dataclass(frozen=True)
class StagedCopyOut:
    recorded: RecordedCopyOutPlan
    claim: CopyOutClaim
    binding: CopyOutStageBinding
    evidence: bytes


class _StageReaderMetadata(_CopyOutReaderMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)


class _StageWriterMetadata(_CopyOutWriterMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)


def _claim(
    recorded: RecordedCopyOutPlan,
    operation: CopyOutOperationId,
    token: CopyOutClaimToken,
) -> CopyOutClaim:
    return CopyOutClaim(
        recorded.plan.repository,
        operation,
        recorded.identity,
        recorded.plan.target_state,
        token,
    )


def _read_stage(
    db: sqlite3.Connection, recorded: RecordedCopyOutPlan
) -> StagedCopyOut | None:
    row = db.execute(
        """SELECT r.operation,a.token,s.binding,s.marker,s.evidence
           FROM copy_out_staged s LEFT JOIN copy_out_stage_request r USING(plan)
           LEFT JOIN copy_out_stage_attempt a ON a.plan=s.plan AND a.token=s.token
           WHERE s.plan=?""",
        (recorded.identity.raw,),
    ).fetchone()
    if row is None:
        return None
    try:
        operation, token, binding, marker, evidence = row
        expected = _claim(
            recorded, CopyOutOperationId(operation), CopyOutClaimToken(token)
        )
        seal = CopyOutStageBinding.decode(binding)
        if (
            CopyOutClaim.decode(marker) != expected
            or seal.root.scope != recorded.plan.store_root.scope
            or recorded.plan.store_root
            in (seal.staging, seal.parent, seal.root, seal.metadata)
            or type(evidence) is not bytes
            or len(evidence) != 32
        ):
            raise StoreError(
                "InvalidStore", "copy-out stage differs from its original Plan"
            )
        return StagedCopyOut(recorded, expected, seal, evidence)
    except (ContentError, ValueError, TypeError) as error:
        raise StoreError(
            "InvalidStore", f"invalid copy-out stage record: {error}"
        ) from error


def _check_destination(
    metadata: _AttachmentMetadata, recorded: RecordedCopyOutPlan
) -> None:
    plan = recorded.plan
    if _survey_destination(metadata, plan.parent.components, plan.leaf) != (
        plan.parent,
        plan.store_root,
    ):
        raise StoreError(
            "RecoveryRequired", "copy-out Plan parent or store binding changed"
        )


class CopyOutStageReader(CopyOutPlanReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _StageReaderMetadata.open(path, repository, timeout=timeout, read_only=True)
        )

    def inspect_copy_out_stage(
        self, space: WorkspaceId, key: bytes
    ) -> StagedCopyOut | None:
        """Read the historical stage receipt without resampling the filesystem."""
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            metadata._state(db, space)
            recorded = _lookup_plan(metadata, db, space, key)
            return None if recorded is None else _read_stage(db, recorded)


class CopyOutStageStore(CopyOutPlanStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_StageWriterMetadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_StageWriterMetadata.open(path, repository, timeout=timeout))

    def stage_copy_out(
        self, space: WorkspaceId, *, key: bytes, plan: CopyOutPlanId
    ) -> StagedCopyOut:
        """Build and sync the exact Save privately, or reverify the sealed stage."""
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
                staged = _read_stage(db, recorded)
            if staged is not None:
                private = PrivateCopyOutStage(
                    metadata._files,
                    recorded.plan,
                    staged.claim,
                    limits=metadata._capture_export_limits,
                )
                if private.verify(staged.binding, sync=False) != staged.evidence:
                    raise StoreError(
                        "RecoveryRequired", "sealed copy-out stage inventory changed"
                    )
                self._seal_replay()
                return staged

            _check_destination(metadata, recorded)
            target = load_copy_out_state(
                recorded.plan.target_state,
                metadata._files.read,
                limits=metadata._capture_export_limits,
            )
            _check_destination(metadata, recorded)
            with metadata._transaction("copy-out-stage-attempt") as db:
                _avoid_recorded_roots(db, recorded.plan.parent)
                existing = db.execute(
                    "SELECT operation FROM copy_out_stage_request WHERE plan=?",
                    (plan.raw,),
                ).fetchone()
                if existing is None:
                    operation = CopyOutOperationId(os.urandom(16))
                    db.execute(
                        "INSERT INTO copy_out_stage_request VALUES(?,?)",
                        (plan.raw, operation.raw),
                    )
                else:
                    operation = CopyOutOperationId(existing[0])
                token = CopyOutClaimToken(os.urandom(16))
                db.execute(
                    "INSERT INTO copy_out_stage_attempt VALUES(?,?)",
                    (token.raw, plan.raw),
                )
            claim = _claim(recorded, operation, token)
            private = PrivateCopyOutStage(
                metadata._files,
                recorded.plan,
                claim,
                limits=metadata._capture_export_limits,
            )
            binding = private.build(target)
            evidence = private.verify(binding, sync=True)
            with metadata._transaction("copy-out-stage") as db:
                db.execute(
                    "INSERT INTO copy_out_staged VALUES(?,?,?,?,?)",
                    (plan.raw, token.raw, binding.encode(), claim.encode(), evidence),
                )
            return StagedCopyOut(recorded, claim, binding, evidence)
