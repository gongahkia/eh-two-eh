"""Publish the confirmed Safety stage and reserve its recovery Save before moves."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import codec, restore_safety_ready_schema
from .attachment_writer import _native_errors
from .identities import RepositoryId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_applying_store import _Application, _equal, _lookup, _required
from .restore_materialized_store import _event
from .restore_operation_progress import MAX_SERIAL, OperationAction, OperationPhase
from .restore_operation_store import RestoreOperation, _append, _at_serial
from .restore_prepared_store import _expected_serial, _prepared_next, _private_stage
from .restore_recovery_store import _generation, _prior_evidence
from .restore_safety_native import safety_projection
from .restore_safety_store import (
    RestoreSafetyReader,
    RestoreSafetyStore,
    SafetyPlan,
    _read_plan,
    _reservation,
    _SafetyReaderMetadata,
    _SafetyWriterMetadata,
    _verify_safety,
)


@dataclass(frozen=True)
class SafetyReady:
    operation: RestoreOperation
    plan: SafetyPlan
    reserved_sequence: int | None


def _latest_reservation(db: sqlite3.Connection, operation: bytes) -> int | None:
    result: int | None = db.execute(
        "SELECT max(reserved_seq) FROM restore_safety_ready WHERE operation=?",
        (operation,),
    ).fetchone()[0]
    return result


class _SafetyReadyReaderMetadata(_SafetyReaderMetadata):
    profile = restore_safety_ready_schema.PROFILE
    _marker_prefix = restore_safety_ready_schema.MARKER
    _expected_schema = staticmethod(restore_safety_ready_schema.expected_schema)
    _latest_recovery_reservation = staticmethod(_latest_reservation)


class _SafetyReadyWriterMetadata(_SafetyWriterMetadata):
    profile = restore_safety_ready_schema.PROFILE
    _marker_prefix = restore_safety_ready_schema.MARKER
    _expected_schema = staticmethod(restore_safety_ready_schema.expected_schema)
    _install_schema = staticmethod(restore_safety_ready_schema.install)
    _latest_recovery_reservation = staticmethod(_latest_reservation)


def _row(ready: SafetyReady) -> tuple[object, ...]:
    op, plan = ready.operation, ready.plan
    return (
        op.identity.raw,
        plan.intent.generation,
        op.progress.serial,
        plan.intent.identity.raw,
        codec.encode(plan.stage.value()),
        plan.staged_digest,
        plan.draft.observed_state.raw,
        op.plan.intent.source.sequence,
        ready.reserved_sequence,
    )


def _read_ready(
    db: sqlite3.Connection, context: _Application, serial: int
) -> SafetyReady | None:
    row = db.execute(
        """SELECT r.operation,r.generation,r.serial,r.intent,r.native,r.stage_digest,
                  r.observed,r.parent_seq,r.reserved_seq,
                  (SELECT max(prior.reserved_seq) FROM restore_safety_ready prior
                   WHERE prior.operation=r.operation AND prior.serial<r.serial)
           FROM restore_safety_ready r WHERE r.operation=? AND r.serial=?""",
        (context.operation.identity.raw, serial + 1),
    ).fetchone()
    if row is None:
        return None
    confirmed = _generation(db, context, row[1])
    if confirmed is None or confirmed.operation.progress.serial != serial:
        raise StoreError(
            "InvalidStore", "Safety stage publication lacks its exact confirmation"
        )
    plan = _read_plan(db, context, confirmed.draft)
    op = _at_serial(db, context.operation, serial + 1)
    available = _prepared_next(context.inputs, context.prepared, row[9])
    result = SafetyReady(
        op, plan, _reservation(context, plan.draft.observed_state, available)
    )
    if op.progress.action is not OperationAction.RECOVERY_SAFETY_READY or row[
        :9
    ] != _row(result):
        raise StoreError(
            "InvalidStore", "Safety stage publication differs from its receipt"
        )
    return result


class RestoreSafetyReadyReader(RestoreSafetyReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _SafetyReadyReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_safety_ready(
        self, space: WorkspaceId, key: bytes, confirmed_serial: int
    ) -> SafetyReady | None:
        _workspace_id(space)
        _key(key)
        _expected_serial(confirmed_serial)
        if confirmed_serial == MAX_SERIAL:
            return None
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            context = _lookup(metadata, db, space, key)
            return (
                None if context is None else _read_ready(db, context, confirmed_serial)
            )


class RestoreSafetyReadyStore(RestoreSafetyStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _SafetyReadyWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_SafetyReadyWriterMetadata.open(path, repository, timeout=timeout))

    def _insert_ready(self, db: sqlite3.Connection, receipt: SafetyReady) -> None:
        db.execute(
            "INSERT INTO restore_safety_ready VALUES(?,?,?,?,?,?,?,?,?)", _row(receipt)
        )

    def publish_safety_stage(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> SafetyReady:
        """Record numbered private placement and any reservation under the confirmed serial."""
        _workspace_id(space)
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                replay = (
                    None
                    if expected_serial == MAX_SERIAL
                    else _read_ready(db, context, expected_serial)
                )
                if replay is None:
                    current = context.operation.progress
                    if (
                        current.serial != expected_serial
                        or current.action is not OperationAction.RECOVER_SAFETY
                    ):
                        raise StoreError(
                            "Stale",
                            "Safety stage publication needs the exact confirmed serial",
                        )
                    context.check_recovery_space()
                    generation = db.execute(
                        "SELECT generation FROM restore_recovery_generation WHERE operation=? AND serial=?",
                        (context.operation.identity.raw, expected_serial),
                    ).fetchone()
                    if (
                        generation is None
                        or (confirmed := _generation(db, context, generation[0]))
                        is None
                    ):
                        raise StoreError(
                            "InvalidStore",
                            "Safety stage publication lacks its confirmation",
                        )
                    plan = _read_plan(db, context, confirmed.draft)
                    number = plan.intent.generation
                    pairs, earlier = _prior_evidence(db, context, number)
            if replay is not None:
                self._seal_replay()
                return replay

            outcome = _event(
                context, OperationAction.RECOVERY_SAFETY_READY, OperationPhase.RECOVERY
            )
            reserved = _reservation(
                context, plan.draft.observed_state, context.expected_next
            )
            inputs = safety_projection(metadata, context, number)
            private = _private_stage(metadata, inputs)
            stage = plan.stage.in_scope(inputs.binding.keys[-1].scope)
            nonce = plan.intent.nonce
            with _native_errors():
                leaf = private.locate(nonce, generation=number)
            if leaf == plan.candidate:
                _verify_safety(metadata, context, plan, number, pairs, earlier)
                with _native_errors():
                    private.publish(leaf, stage, generation=number)
            _verify_safety(
                metadata, context, plan, number, pairs, earlier, published=True
            )

            receipt = SafetyReady(outcome, plan, reserved)
            with metadata._transaction("restore-safety-ready") as db:
                _equal(metadata, db, space, key, context)
                self._insert_ready(db, receipt)
                _append(db, outcome)
            return receipt
