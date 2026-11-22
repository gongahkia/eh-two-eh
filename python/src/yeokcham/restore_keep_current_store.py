"""Materialize the exact confirmed keep-current Recovery without moving files."""

import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self

from . import restore_keep_current_schema
from .attachment_control import _array
from .attachment_reader import _AttachmentMetadata
from .errors import ContentError
from .identities import ContentId, RepositoryId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_applying_store import (
    _Application,
    _equal,
    _lookup,
    _publish_observation,
    _required,
)
from .restore_materialized_control import MaterializedProof, materialized_proof
from .restore_materialized_store import MaterializationResult, _event, _reason
from .restore_operation_progress import (
    OperationAction,
    OperationPhase,
    OperationProgress,
)
from .restore_operation_store import (
    RestoreOperation,
    _append,
    _at_serial,
    _lookup_operation,
)
from .restore_prepared_store import _check_reserved, _expected_serial
from .restore_recovery_control import RecoveryMode
from .restore_recovery_store import (
    RecoveryGeneration,
    RestoreRecoveryReader,
    RestoreRecoveryStore,
    _generation,
    _latest_generation,
    _prior_evidence,
    _read_evidence,
    _RecoveryObservationChanged,
    _RecoveryReaderMetadata,
    _RecoveryWriterMetadata,
    _requalify,
)
from .restore_staged_plan import _decode_control, _digest, _observation_prefix

_SUCCESS = OperationAction.RECOVERY_MATERIALIZE
_PAUSE = OperationAction.RECOVERY_MATERIALIZE_PAUSE
_RESUME = OperationAction.RECOVERY_MATERIALIZE_RESUME
_SWITCHED = (
    OperationAction.RECOVERY_COMMIT,
    OperationAction.RECOVERY_COMPLETE,
    OperationAction.RECOVERY_COMPLETE_PAUSE,
    OperationAction.RECOVERY_COMPLETE_RESUME,
)
_PROVEN = (
    _SUCCESS,
    *_SWITCHED,
    OperationAction.RECOVERY_COMMIT_PAUSE,
    OperationAction.RECOVERY_COMMIT_RESUME,
)


@dataclass(frozen=True)
class _KeepRow:
    generation: int
    serial: int
    intent: bytes
    state: bytes
    retained: bytes
    observation: bytes
    digest: bytes
    wire: bytes


class _KeepReaderMetadata(_RecoveryReaderMetadata):
    profile = restore_keep_current_schema.PROFILE
    _marker_prefix = restore_keep_current_schema.MARKER
    _expected_schema = staticmethod(restore_keep_current_schema.expected_schema)


class _KeepWriterMetadata(_RecoveryWriterMetadata):
    profile = restore_keep_current_schema.PROFILE
    _marker_prefix = restore_keep_current_schema.MARKER
    _expected_schema = staticmethod(restore_keep_current_schema.expected_schema)
    _install_schema = staticmethod(restore_keep_current_schema.install)


def _confirmed(db: sqlite3.Connection, context: _Application) -> RecoveryGeneration:
    generation = _generation(db, context, _latest_generation(db, context))
    if generation is None:
        raise StoreError("InvalidStore", "Recovery lacks its current confirmation")
    if generation.draft.intent.mode is not RecoveryMode.KEEP_CURRENT:
        raise StoreError(
            "Stale", "Keep current needs a confirmed keep-current Recovery"
        )
    return generation


def _record(
    db: sqlite3.Connection, context: _Application
) -> tuple[_KeepRow, RecoveryGeneration] | None:
    raw = db.execute(
        """SELECT generation,serial,intent,state,retained,observation,digest,wire
           FROM restore_keep_current WHERE operation=?""",
        (context.operation.identity.raw,),
    ).fetchone()
    current = context.operation.progress
    if raw is None:
        if current.action in _PROVEN:
            raise StoreError(
                "InvalidStore", "Keep current lacks its Materialized proof"
            )
        return None
    row = _KeepRow(*raw)
    confirmed = _confirmed(db, context)
    draft = confirmed.draft
    if (
        current.action not in _PROVEN
        or not 0 < row.serial <= current.serial
        or _at_serial(db, context.operation, row.serial).progress.action is not _SUCCESS
        or not confirmed.operation.progress.serial < row.serial
        or _at_serial(db, context.operation, row.serial - 1).progress.phase
        is not OperationPhase.RECOVERY
        or (row.generation, row.intent, row.state, row.retained)
        != (
            draft.intent.generation,
            draft.intent.identity.raw,
            draft.intent.result.raw,
            draft.stage_state.raw,
        )
    ):
        raise StoreError(
            "InvalidStore", "Keep current proof differs from its confirmed Recovery"
        )
    return row, confirmed


def _proof(
    confirmed: RecoveryGeneration, serial: int, observation: bytes
) -> MaterializedProof:
    draft = confirmed.draft
    return materialized_proof(
        draft.intent.operation,
        draft.intent.identity,
        draft.intent.result,
        draft.stage_state,
        serial,
        serial,
        observation,
        (),
        generation=draft.intent.generation,
    )


def _load(
    metadata: _AttachmentMetadata,
    context: _Application,
    row: _KeepRow,
    confirmed: RecoveryGeneration,
) -> MaterializationResult:
    draft = confirmed.draft
    try:
        observation = _read_evidence(metadata, ContentId(row.observation))
        original = _read_evidence(metadata, draft.observation)
        old = _array(_decode_control(original), 12)
        new = _array(_decode_control(observation), 12)
        proof = _proof(confirmed, row.serial - 1, observation)
        if (
            _digest(b"observation", b"v2", original) != draft.intent.observation
            or new[:6] != _observation_prefix(context.inputs, draft.intent.result)
            or new[:6] != old[:6]
            or new[9:] != old[9:]
            or (proof.wire, proof.digest) != (row.wire, row.digest)
        ):
            raise ValueError(
                "Materialized observation does not bind the confirmed State"
            )
    except (TypeError, ValueError) as error:
        raise StoreError(
            "InvalidStore", f"invalid Keep current proof: {error}"
        ) from error
    when = OperationProgress(row.serial, _SUCCESS, OperationPhase.MATERIALIZED)
    return MaterializationResult(replace(context.operation, progress=when), proof)


class RestoreKeepCurrentReader(RestoreRecoveryReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _KeepReaderMetadata.open(path, repository, timeout=timeout, read_only=True)
        )

    def _materialized(
        self, space: WorkspaceId, key: bytes, *, verify: bool
    ) -> MaterializationResult | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader():
            with metadata._connection() as db:
                context = _lookup(metadata, db, space, key)
                record = None if context is None else _record(db, context)
                if record is not None and verify:
                    assert context is not None
                    pairs, earlier = _prior_evidence(db, context, record[0].generation)
            if record is not None:
                assert context is not None
                row, confirmed = record
                result = _load(metadata, context, row, confirmed)
                if verify:
                    if context.operation.progress.action not in _SWITCHED:
                        _check_reserved(context.state, context.inputs, context.prepared)
                    _requalify(
                        metadata,
                        context,
                        confirmed.draft,
                        row.generation,
                        pairs,
                        earlier,
                    )
                return result
        return super()._materialized(space, key, verify=verify)


class RestoreKeepCurrentStore(RestoreRecoveryStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_KeepWriterMetadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_KeepWriterMetadata.open(path, repository, timeout=timeout))

    def materialize_restore(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> MaterializationResult:
        _workspace_id(space)
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            current = _lookup_operation(metadata, db, space, key)
            recovery = False
            if current is not None and current.progress.serial == expected_serial:
                recovery = current.progress.phase is OperationPhase.RECOVERY
            elif current is not None and current.progress.serial > expected_serial:
                replay = _at_serial(db, current, expected_serial + 1)
                recovery = replay.progress.action in (_SUCCESS, _PAUSE)
        if recovery:
            return self.keep_current_files(
                space, key=key, expected_serial=expected_serial
            )
        return super().materialize_restore(
            space, key=key, expected_serial=expected_serial
        )

    def keep_current_files(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> MaterializationResult:
        """Record the verified current State and a zero-action Materialized proof."""
        return self._keep(space, key, expected_serial, resume=False)

    def resume_keep_current(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        """Requalify the same confirmed generation behind a Keep current pause."""
        return self._keep(space, key, expected_serial, resume=True).operation

    def _keep(
        self, space: WorkspaceId, key: bytes, expected_serial: int, *, resume: bool
    ) -> MaterializationResult:
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                current = context.operation
                record = _record(db, context)
                replay = (
                    _at_serial(db, current, expected_serial + 1)
                    if expected_serial < current.progress.serial
                    else None
                )
                if replay is None:
                    eligible = (
                        current.progress.action is _PAUSE
                        if resume
                        else current.progress.phase is OperationPhase.RECOVERY
                    )
                    if current.progress.serial != expected_serial or not eligible:
                        raise StoreError(
                            "Stale",
                            "Keep current needs the exact Recovery or pause serial",
                        )
                    confirmed = _confirmed(db, context)
                    generation = confirmed.draft.intent.generation
                    pairs, earlier = _prior_evidence(db, context, generation)
            if replay is not None:
                allowed = (_RESUME,) if resume else (_SUCCESS, _PAUSE)
                if replay.progress.action not in allowed:
                    raise StoreError(
                        "Stale", "original serial has a different transition"
                    )
                self._seal_replay()
                if replay.progress.action is _SUCCESS:
                    assert record is not None
                    return _load(metadata, context, *record)
                return MaterializationResult(replay, None)

            outcome = _event(
                context,
                _RESUME if resume else _SUCCESS,
                OperationPhase.RECOVERY if resume else OperationPhase.MATERIALIZED,
            )
            proof = None
            observation_id = None
            try:
                _check_reserved(context.state, context.inputs, context.prepared)
                observation = _requalify(
                    metadata,
                    context,
                    confirmed.draft,
                    generation,
                    pairs,
                    earlier,
                    sync=not resume,
                )
                if not resume:
                    observation_id = _publish_observation(metadata, observation)
                    proof = _proof(confirmed, expected_serial, observation)
            except (StoreError, ContentError, OSError) as error:
                if resume:
                    raise
                reason = (
                    error.reason
                    if isinstance(error, _RecoveryObservationChanged)
                    else _reason(error)
                )
                outcome = _event(context, _PAUSE, OperationPhase.PAUSED, reason)
            with metadata._transaction("restore-keep-current") as db:
                _equal(metadata, db, space, key, context)
                if _confirmed(db, context) != confirmed:
                    raise StoreError(
                        "Stale", "Recovery confirmation changed before Materialized"
                    )
                if proof is not None and observation_id is not None:
                    db.execute(
                        "INSERT INTO restore_keep_current VALUES(?,?,?,?,?,?,?,?,?)",
                        (
                            current.identity.raw,
                            generation,
                            outcome.progress.serial,
                            confirmed.confirmation.intent.raw,
                            proof.state.raw,
                            proof.retained_state.raw,
                            observation_id.raw,
                            proof.digest,
                            proof.wire,
                        ),
                    )
                _append(db, outcome)
            return MaterializationResult(outcome, proof)
