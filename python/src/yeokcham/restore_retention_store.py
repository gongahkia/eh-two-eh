"""Retain attached working bytes under the original restore operation."""

import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Self

from . import content, restore_retention_schema
from .attached_observation import observe_attached
from .errors import Code, ContentError
from .identities import RepositoryId, SnapshotId, StoredObjectId, WorkspaceId
from .object_files import StoreError
from .observation import ObservationRefused, RawPath
from .private_store import MAX_SEQUENCE, _key, _workspace_id
from .restore_ignore import check_rule_visibility, hidden_paths, retained_rules
from .restore_operation_progress import MAX_SERIAL, OperationPhase, RestoreOperationId
from .restore_operation_store import (
    RestoreOperation,
    RestoreOperationReader,
    RestoreOperationStore,
    _inputs,
    _lookup_operation,
    _OperationReaderMetadata,
    _OperationWriterMetadata,
)
from .restore_preview import _same_entry
from .restore_selection import compose_restore


class RetainedRole(StrEnum):
    BASELINE = "baseline"
    TARGET = "target"
    WORKING = "working"


@dataclass(frozen=True)
class RetentionCheckpoint:
    operation: RestoreOperationId
    capture_key: bytes
    serial: int
    baseline: SnapshotId
    target: SnapshotId
    working: SnapshotId


class _RetentionReaderMetadata(_OperationReaderMetadata):
    profile = restore_retention_schema.PROFILE
    _marker_prefix = restore_retention_schema.MARKER
    _expected_schema = staticmethod(restore_retention_schema.expected_schema)


class _RetentionWriterMetadata(_OperationWriterMetadata):
    profile = restore_retention_schema.PROFILE
    _marker_prefix = restore_retention_schema.MARKER
    _expected_schema = staticmethod(restore_retention_schema.expected_schema)
    _install_schema = staticmethod(restore_retention_schema.install)


def _checkpoint(
    operation: RestoreOperation,
    capture_key: bytes,
    serial: int,
    baseline: bytes,
    target: bytes,
    working: bytes,
) -> RetentionCheckpoint:
    intent = operation.plan.intent
    try:
        _key(capture_key)
        if not (
            type(serial) is int
            and 0 <= serial <= operation.progress.serial
            and baseline == intent.source_state.raw
            and (
                bool(operation.plan.paths)
                or intent.carry is not None
                or target == intent.materialization_state.raw
            )
            and (
                intent.accepted is None
                or intent.carry is not None
                or working == baseline
            )
        ):
            raise ValueError("retention scope differs from its original Plan")
        target_snapshot = SnapshotId(target)
        working_snapshot = SnapshotId(working)
    except (ValueError, TypeError) as error:
        raise StoreError(
            "InvalidStore", "invalid restore retention checkpoint"
        ) from error
    return RetentionCheckpoint(
        operation.identity,
        capture_key,
        serial,
        intent.source_state,
        target_snapshot,
        working_snapshot,
    )


def _lookup_checkpoint(
    db: sqlite3.Connection, operation: RestoreOperation, capture_key: bytes
) -> RetentionCheckpoint | None:
    row = db.execute(
        """SELECT key,serial,baseline,target,working FROM restore_retention
           WHERE operation=? AND key=?""",
        (operation.identity.raw, capture_key),
    ).fetchone()
    return None if row is None else _checkpoint(operation, *row)


class RestoreRetentionReader(RestoreOperationReader):
    """Read retained State closures without opening working files."""

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _RetentionReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_retention(
        self, space: WorkspaceId, key: bytes, capture_key: bytes
    ) -> RetentionCheckpoint | None:
        with self._retention(space, key, capture_key) as checkpoint:
            return checkpoint

    def retention_history(
        self, space: WorkspaceId, key: bytes, *, after: bytes = b"", limit: int = 1000
    ) -> tuple[RetentionCheckpoint, ...]:
        """Return a page in raw capture-key order."""
        _workspace_id(space)
        _key(key)
        if (
            type(after) is not bytes
            or len(after) > 128
            or type(limit) is not int
            or not 1 <= limit <= 1000
        ):
            raise ValueError("invalid restore retention history bounds")
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            operation = _lookup_operation(metadata, db, space, key)
            if operation is None:
                return ()
            return tuple(
                _checkpoint(operation, *row)
                for row in db.execute(
                    """SELECT key,serial,baseline,target,working FROM restore_retention
                       WHERE operation=? AND key>? ORDER BY key LIMIT ?""",
                    (operation.identity.raw, after, limit),
                )
            )

    @contextmanager
    def _retention(
        self, space: WorkspaceId, key: bytes, capture_key: bytes
    ) -> Iterator[RetentionCheckpoint | None]:
        _workspace_id(space)
        _key(key)
        _key(capture_key)
        metadata = self._metadata
        with metadata._reader():
            with metadata._connection() as db:
                operation = _lookup_operation(metadata, db, space, key)
                checkpoint = (
                    None
                    if operation is None
                    else _lookup_checkpoint(db, operation, capture_key)
                )
            yield checkpoint

    def read_retained_state(
        self,
        space: WorkspaceId,
        key: bytes,
        capture_key: bytes,
        role: RetainedRole,
        *,
        max_file_bytes: int = 0,
    ) -> dict[RawPath, content.Entry]:
        if type(role) is not RetainedRole:
            raise TypeError("RetainedRole required")
        with self._retention(space, key, capture_key) as checkpoint:
            if checkpoint is None:
                raise ContentError(
                    Code.UNAVAILABLE, "restore retention checkpoint not found"
                )
            snapshots = {
                RetainedRole.BASELINE: checkpoint.baseline,
                RetainedRole.TARGET: checkpoint.target,
                RetainedRole.WORKING: checkpoint.working,
            }
            return self._metadata._tree(snapshots[role], max_file_bytes=max_file_bytes)

    def displaced_paths(
        self, space: WorkspaceId, key: bytes, capture_key: bytes
    ) -> tuple[RawPath, ...]:
        """List retained working paths a restore to the target would change or remove."""
        with self._retention(space, key, capture_key) as checkpoint:
            if checkpoint is None:
                raise ContentError(
                    Code.UNAVAILABLE, "restore retention checkpoint not found"
                )
            working = self._metadata._tree(checkpoint.working, max_file_bytes=0)
            target = self._metadata._tree(checkpoint.target, max_file_bytes=0)
            return tuple(
                sorted(
                    path
                    for path, entry in working.items()
                    if path not in target or not _same_entry(entry, target[path])
                )
            )


class RestoreRetentionStore(RestoreOperationStore):
    """Publish safety State and retain it with the exact target and baseline."""

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _RetentionWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_RetentionWriterMetadata.open(path, repository, timeout=timeout))

    def retain_state(
        self,
        space: WorkspaceId,
        *,
        key: bytes,
        capture_key: bytes,
        expected_serial: int,
    ) -> RetentionCheckpoint:
        """Capture a new working State or replay the exact committed capture key."""
        _key(key)
        _key(capture_key)
        if type(expected_serial) is not int or not 0 <= expected_serial <= MAX_SERIAL:
            raise ValueError("invalid restore operation serial")
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                operation = _lookup_operation(metadata, db, space, key)
                if operation is None:
                    raise ContentError(
                        Code.UNAVAILABLE, "restore operation not found for original key"
                    )
                retained = _lookup_checkpoint(db, operation, capture_key)
                if retained is None:
                    metadata._require_in_place_binding(
                        db, space, operation.plan.intent.rebind
                    )
                    if operation.progress.phase in (
                        OperationPhase.COMPLETED,
                        OperationPhase.CANCELLED,
                    ):
                        raise StoreError(
                            "Stale", "terminal restore retention is closed"
                        )
                    if expected_serial != operation.progress.serial:
                        raise StoreError("Stale", "restore operation serial changed")
                    _, evidence = _inputs(metadata, db, operation)
            if retained is not None:
                if retained.serial != expected_serial:
                    raise StoreError(
                        "RequestMismatch", "retention key has a different serial"
                    )
                self._seal_replay()
                return retained

            baseline = operation.plan.intent.source_state
            target = operation.plan.intent.materialization_state
            updating = operation.plan.intent.accepted is not None
            carry = operation.plan.intent.carry
            paths = operation.plan.paths
            metadata._verify(baseline)
            if target != baseline:
                metadata._verify(target)
            assert evidence.seal is not None
            rules = (
                retained_rules(target, metadata._files.read)
                if metadata._fixed_restore_ignore and not (paths or updating)
                else None
            )
            observe = partial(
                observe_attached,
                evidence.claim,
                evidence.seal,
                limits=metadata._restore_observation_limits,
                protected=metadata._protected_directories(),
            )
            with ExitStack() as scans:
                observed = scans.enter_context(
                    observe(
                        fixed_rules=rules,
                        discover_rules=rules is not None,
                        use_ignore_rules=(bool(paths) or updating)
                        and metadata._fixed_restore_ignore,
                    )
                )
                if (
                    metadata._fixed_restore_ignore
                    and not (paths or updating)
                    and rules is None
                    and isinstance(observed, ObservationRefused)
                    and observed.code == "IgnoreUnsupported"
                    and observed.detail == "only blank and comment lines supported"
                ):
                    target_inventory = retained_rules(
                        target, metadata._files.read, include_inert=True
                    )
                    if target_inventory:
                        rules = target_inventory
                        observed = scans.enter_context(
                            observe(fixed_rules=rules, discover_rules=True)
                        )
                if isinstance(observed, ObservationRefused):
                    if isinstance(observed.code, Code):
                        raise ContentError(observed.code, observed.detail)
                    raise StoreError(
                        "RecoveryRequired",
                        f"attached observation {observed.code}: {observed.detail}",
                    )
                working = observed.snapshot
                if updating and carry is None and working != baseline:
                    raise StoreError(
                        "DirtyCheckout",
                        "Working files have unsaved changes. Run diff to inspect them. "
                        "Preview update RECORD --carry to keep them in this checkout.",
                    )
                if rules is not None:
                    before = retained_rules(
                        working, observed.resolve, include_inert=True
                    )
                    try:
                        check_rule_visibility(
                            before,
                            rules,
                            observed.evidence,
                            hidden=hidden_paths(
                                working, observed.resolve, before, rules
                            ),
                        )
                    except ContentError as error:
                        if error.code is not Code.INTEGRITY:
                            raise
                        raise StoreError("RecoveryRequired", str(error)) from error
                if paths or carry is not None:

                    def resolve(identity: StoredObjectId) -> bytes | None:
                        return observed.resolve(identity) or metadata._files.read(
                            identity
                        )

                    if carry is None:
                        target, trees = compose_restore(working, target, resolve, paths)
                    else:
                        from .checkout_update import merge_update

                        choices = operation.plan.carry_choices
                        assert choices is not None
                        if (
                            working != baseline
                            and operation.plan.intent.next_sequence == MAX_SEQUENCE - 1
                        ):
                            raise StoreError(
                                "Exhausted",
                                "update needs room for a safety Save and its result",
                            )
                        merged = merge_update(
                            carry[0], target, working, resolve, choices
                        )
                        target, trees = merged.state, merged.frames
                    metadata._publish(
                        target,
                        lambda identity: trees.get(identity) or resolve(identity),
                    )
                metadata._publish(working, observed.resolve)

            with metadata._transaction("restore-retention") as db:
                if _lookup_operation(metadata, db, space, key) != operation:
                    raise StoreError("Stale", "restore operation changed before COMMIT")
                db.execute(
                    "INSERT INTO restore_retention VALUES(?,?,?,?,?,?)",
                    (
                        operation.identity.raw,
                        capture_key,
                        expected_serial,
                        baseline.raw,
                        target.raw,
                        working.raw,
                    ),
                )
            return RetentionCheckpoint(
                operation.identity,
                capture_key,
                expected_serial,
                baseline,
                target,
                working,
            )
