"""Authorize and acknowledge one exclusive whole-directory copy-out publication."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Self

from . import copy_out_applying_schema as schema
from .copy_out_plan import CopyOutPlanId
from .copy_out_plan_store import RecordedCopyOutPlan, _avoid_recorded_roots
from .copy_out_plan_store import _lookup as _lookup_plan
from .copy_out_prepared_store import (
    CopyOutPreparedReader,
    CopyOutPreparedStore,
    PreparedCopyOut,
    _PreparedReaderMetadata,
    _PreparedWriterMetadata,
    _read_prepared,
)
from .copy_out_publish_native import CopyOutPublisher
from .copy_out_stage_native import PrivateCopyOutStage
from .copy_out_stage_store import _check_destination
from .errors import Code, ContentError
from .identities import RepositoryId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_stage import load_copy_out_state


@dataclass(frozen=True)
class ApplyingCopyOut:
    prepared: PreparedCopyOut


@dataclass(frozen=True)
class PublishedCopyOut:
    applying: ApplyingCopyOut
    evidence: bytes


@dataclass(frozen=True)
class PausedCopyOut:
    applying: ApplyingCopyOut
    code: Literal["DestinationExists", "RecoveryRequired"]


class _ApplyingReaderMetadata(_PreparedReaderMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)


class _ApplyingWriterMetadata(_PreparedWriterMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)


def _read_applying(
    db: sqlite3.Connection, recorded: RecordedCopyOutPlan
) -> ApplyingCopyOut | None:
    row = db.execute(
        "SELECT operation,token,evidence FROM copy_out_applying WHERE plan=?",
        (recorded.identity.raw,),
    ).fetchone()
    if row is None:
        return None
    prepared = _read_prepared(db, recorded)
    if prepared is None or row != (
        prepared.staged.claim.operation.raw,
        prepared.staged.claim.token.raw,
        prepared.staged.evidence,
    ):
        raise StoreError("InvalidStore", "Applying differs from the Prepared copy-out")
    return ApplyingCopyOut(prepared)


def _read_publication(
    db: sqlite3.Connection, applying: ApplyingCopyOut
) -> PublishedCopyOut | PausedCopyOut | None:
    plan = applying.prepared.staged.recorded.identity.raw
    published = db.execute(
        "SELECT evidence FROM copy_out_published WHERE plan=?", (plan,)
    ).fetchone()
    paused = db.execute(
        "SELECT code FROM copy_out_publication_pause WHERE plan=?", (plan,)
    ).fetchone()
    if published is not None:
        if (
            paused is not None
            or type(published[0]) is not bytes
            or len(published[0]) != 32
        ):
            raise StoreError("InvalidStore", "invalid copy-out publication receipt")
        return PublishedCopyOut(applying, published[0])
    if paused is not None:
        code = paused[0]
        if code not in ("DestinationExists", "RecoveryRequired"):
            raise StoreError("InvalidStore", "invalid copy-out pause")
        return PausedCopyOut(applying, code)
    return None


def _request(space: WorkspaceId, key: bytes, plan: CopyOutPlanId) -> None:
    _workspace_id(space)
    _key(key)
    if type(plan) is not CopyOutPlanId:
        raise TypeError("exact CopyOutPlanId required")


def _exact_plan(
    recorded: RecordedCopyOutPlan | None, plan: CopyOutPlanId
) -> RecordedCopyOutPlan:
    if recorded is None:
        raise ContentError(Code.UNAVAILABLE, "copy-out Plan not found for original key")
    if recorded.identity != plan:
        raise StoreError(
            "RequestMismatch", "original key identifies a different copy-out Plan"
        )
    return recorded


class CopyOutApplyingReader(CopyOutPreparedReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _ApplyingReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def _inspect_publication(
        self, space: WorkspaceId, key: bytes
    ) -> tuple[ApplyingCopyOut | None, PublishedCopyOut | PausedCopyOut | None]:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            metadata._state(db, space)
            recorded = _lookup_plan(metadata, db, space, key)
            applying = None if recorded is None else _read_applying(db, recorded)
            return applying, None if applying is None else _read_publication(
                db, applying
            )

    def inspect_copy_out_applying(
        self, space: WorkspaceId, key: bytes
    ) -> ApplyingCopyOut | None:
        """Inspect the historical authorization without inspecting filesystem placement."""
        return self._inspect_publication(space, key)[0]

    def inspect_copy_out_publication(
        self, space: WorkspaceId, key: bytes
    ) -> PublishedCopyOut | PausedCopyOut | None:
        """Inspect a historical publication acknowledgment or retained Applying pause."""
        return self._inspect_publication(space, key)[1]


class CopyOutApplyingStore(CopyOutPreparedStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _ApplyingWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_ApplyingWriterMetadata.open(path, repository, timeout=timeout))

    def begin_copy_out(
        self, space: WorkspaceId, *, key: bytes, plan: CopyOutPlanId
    ) -> ApplyingCopyOut:
        """Durably authorize the exact Prepared publication, without moving files."""
        _request(space, key, plan)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                recorded = _exact_plan(_lookup_plan(metadata, db, space, key), plan)
                prepared = _read_prepared(db, recorded)
                applying = _read_applying(db, recorded)
            if applying is not None:
                self._seal_replay()
                return applying
            if prepared is None:
                raise ContentError(Code.UNAVAILABLE, "copy-out Plan needs Prepared")
            staged = prepared.staged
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
                    "RecoveryRequired", "sealed copy-out inventory changed"
                )
            _check_destination(metadata, recorded)
            with metadata._transaction("copy-out-applying") as db:
                if (
                    _lookup_plan(metadata, db, space, key) != recorded
                    or _read_prepared(db, recorded) != prepared
                ):
                    raise StoreError(
                        "Stale", "copy-out context changed before Applying COMMIT"
                    )
                _avoid_recorded_roots(db, recorded.plan.parent)
                db.execute(
                    "INSERT INTO copy_out_applying VALUES(?,?,?,?)",
                    (
                        plan.raw,
                        staged.claim.operation.raw,
                        staged.claim.token.raw,
                        staged.evidence,
                    ),
                )
            return ApplyingCopyOut(prepared)

    def publish_copy_out(
        self, space: WorkspaceId, *, key: bytes, plan: CopyOutPlanId
    ) -> PublishedCopyOut:
        """Exclusively publish the authorized stage, or replay the recorded acknowledgment."""
        _request(space, key, plan)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                recorded = _exact_plan(_lookup_plan(metadata, db, space, key), plan)
                applying = _read_applying(db, recorded)
                outcome = None if applying is None else _read_publication(db, applying)
            if applying is None:
                raise ContentError(
                    Code.UNAVAILABLE, "copy-out publication needs durable Applying"
                )
            if isinstance(outcome, PublishedCopyOut):
                self._seal_replay()
                return outcome
            if isinstance(outcome, PausedCopyOut):
                self._seal_replay()
                raise StoreError(
                    outcome.code, "copy-out is paused; explicit Recovery required"
                )
            staged = applying.prepared.staged
            try:
                with metadata._connection() as db:
                    _avoid_recorded_roots(db, recorded.plan.parent)
                load_copy_out_state(
                    recorded.plan.target_state,
                    metadata._files.read,
                    limits=metadata._capture_export_limits,
                )
                publisher = CopyOutPublisher(
                    metadata._files,
                    recorded.plan,
                    staged.claim,
                    limits=metadata._capture_export_limits,
                )
                evidence = publisher.publish(staged.binding, staged.evidence)
                with metadata._transaction("copy-out-publication") as db:
                    if (
                        _read_applying(db, recorded) != applying
                        or _read_publication(db, applying) is not None
                    ):
                        raise StoreError(
                            "Stale",
                            "copy-out authority changed before publication acknowledgment",
                        )
                    _avoid_recorded_roots(db, recorded.plan.parent)
                    db.execute(
                        "INSERT INTO copy_out_published VALUES(?,?)",
                        (plan.raw, evidence),
                    )
            except (StoreError, ContentError) as error:
                if isinstance(error, StoreError) and error.code in (
                    "UncertainCommit",
                    "StorageFull",
                    "StorageIO",
                    "Busy",
                ):
                    raise
                code: Literal["DestinationExists", "RecoveryRequired"] = (
                    "DestinationExists"
                    if isinstance(error, StoreError)
                    and error.code == "DestinationExists"
                    else "RecoveryRequired"
                )
                try:
                    with metadata._transaction("copy-out-publication-pause") as db:
                        db.execute(
                            "INSERT INTO copy_out_publication_pause VALUES(?,?)",
                            (plan.raw, code),
                        )
                except (StoreError, sqlite3.Error, OSError) as pause_error:
                    pause_error.add_note(f"Copy-out publication was refused: {error}")
                    raise
                raise StoreError(
                    code, "copy-out publication paused; explicit Recovery required"
                ) from error
            return PublishedCopyOut(applying, evidence)
