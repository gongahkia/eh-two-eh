"""Propose and explicitly admit Recovery under the existing paused owner."""

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import content, restore_recovery_schema
from .attachment_reader import _AttachmentMetadata
from .errors import Code, ContentError
from .identities import ContentId, RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_applying_store import (
    _Application,
    _equal,
    _lookup,
    _ProofRow,
    _publish_observation,
    _read_evidence,
    _required,
)
from .restore_cancelled_store import (
    RestoreCancelledReader,
    RestoreCancelledStore,
    _CancelledReaderMetadata,
    _CancelledWriterMetadata,
)
from .restore_materialized_store import _event, _verify_closures
from .restore_numbered_retention import (
    RecoveryStage,
    capture_numbered_stages,
    prior_numbered_stages,
    read_numbered_stages,
    verify_numbered_stages,
)
from .restore_operation_progress import (
    MAX_SERIAL,
    OperationAction,
    OperationPhase,
    PauseReason,
)
from .restore_operation_store import RestoreOperation, _append, _at_serial
from .restore_prepared_store import _expected_serial
from .restore_recovery_control import RecoveryConfirmation, RecoveryIntent, RecoveryMode
from .restore_recovery_native import stage_digest, survey_recovery
from .restore_staged_plan import _digest, decode_observation

_ORIGINS = (
    OperationAction.CANCEL_PAUSE,
    OperationAction.APPLY_PAUSE,
    OperationAction.MATERIALIZE_PAUSE,
    OperationAction.RECOVERY_PAUSE,
    OperationAction.RECOVERY_MATERIALIZE_PAUSE,
)
_NUMBERED_ORIGINS = (
    OperationAction.RECOVERY_SAFETY_PAUSE,
    OperationAction.RECOVERY_SAFETY_MATERIALIZE_PAUSE,
)


@dataclass(frozen=True)
class RecoveryDraft:
    intent: RecoveryIntent
    observation: ContentId
    stage_state: SnapshotId
    stage_evidence: ContentId
    stage_digest: bytes
    source: SnapshotId | None = None
    retained_stages: tuple[RecoveryStage, ...] = ()

    @property
    def observed_state(self) -> SnapshotId:
        return self.intent.result if self.source is None else self.source


@dataclass(frozen=True)
class RecoveryGeneration:
    operation: RestoreOperation
    draft: RecoveryDraft
    confirmation: RecoveryConfirmation


class _RecoveryObservationChanged(StoreError):
    def __init__(self, reason: PauseReason, detail: str):
        super().__init__("Stale", detail)
        self.reason = reason


class _RecoveryReaderMetadata(_CancelledReaderMetadata):
    profile = restore_recovery_schema.PROFILE
    _marker_prefix = restore_recovery_schema.MARKER
    _expected_schema = staticmethod(restore_recovery_schema.expected_schema)


class _RecoveryWriterMetadata(_CancelledWriterMetadata):
    profile = restore_recovery_schema.PROFILE
    _marker_prefix = restore_recovery_schema.MARKER
    _expected_schema = staticmethod(restore_recovery_schema.expected_schema)
    _install_schema = staticmethod(restore_recovery_schema.install)


def _projection(draft: RecoveryDraft) -> tuple[object, ...]:
    intent = draft.intent
    return (
        intent.operation.raw,
        intent.paused_serial,
        intent.generation,
        intent.original_plan.raw,
        intent.identity.raw,
        draft.observed_state.raw,
        intent.safety.raw,
        intent.observation,
        draft.observation.raw,
        draft.stage_state.raw,
        draft.stage_digest,
        draft.stage_evidence.raw,
        intent.nonce,
        intent.encode(),
    )


def _save_numbered_stages(db: sqlite3.Connection, draft: RecoveryDraft) -> None:
    if draft.retained_stages:
        db.executemany(
            "INSERT INTO restore_recovery_numbered VALUES(?,?,?,?,?,?,?)",
            (
                (draft.intent.operation.raw, draft.intent.paused_serial, *stage.row())
                for stage in draft.retained_stages
            ),
        )


def _recovery_origin(context: _Application, action: OperationAction) -> bool:
    return action in _ORIGINS or (
        context.numbered_recovery and action in _NUMBERED_ORIGINS
    )


def _draft(
    db: sqlite3.Connection, context: _Application, serial: int
) -> RecoveryDraft | None:
    row = db.execute(
        """SELECT operation,paused_serial,generation,plan,digest,observed,safety,
                  observation_digest,observation,stage_state,stage_digest,stage_evidence,nonce,wire
           FROM restore_recovery_intent WHERE operation=? AND paused_serial=?""",
        (context.operation.identity.raw, serial),
    ).fetchone()
    if row is None:
        return None
    try:
        intent = RecoveryIntent.decode(row[-1])
        source = (
            SnapshotId(row[5]) if intent.mode is RecoveryMode.RESTORE_SAFETY else None
        )
        retained = read_numbered_stages(db, context, serial)
        value = RecoveryDraft(
            intent,
            ContentId(row[8]),
            SnapshotId(row[9]),
            ContentId(row[11]),
            row[10],
            source,
            retained,
        )
        original = context.operation.plan.intent
        if (
            row != _projection(value)
            or intent.repository != original.repository
            or intent.workspace != original.workspace
            or intent.original_plan != context.prepared.staged.identity
            or intent.safety != context.inputs.checkpoint.working
            or value.stage_digest not in intent.evidence
            or not _recovery_origin(
                context, _at_serial(db, context.operation, serial).progress.action
            )
            or any(stage.digest not in intent.evidence for stage in retained)
        ):
            raise ValueError("Recovery draft differs from its exact paused owner")
        return value
    except (ContentError, TypeError, ValueError) as error:
        raise StoreError("InvalidStore", f"invalid Recovery draft: {error}") from error


def _confirmation(draft: RecoveryDraft) -> RecoveryConfirmation:
    intent = draft.intent
    return RecoveryConfirmation(
        intent.operation, intent.generation, intent.identity, intent.nonce
    )


def _generation(
    db: sqlite3.Connection, context: _Application, generation: int
) -> RecoveryGeneration | None:
    row = db.execute(
        """SELECT serial,paused_serial,digest,nonce,confirmation
           FROM restore_recovery_generation WHERE operation=? AND generation=?""",
        (context.operation.identity.raw, generation),
    ).fetchone()
    if row is None:
        return None
    serial, paused, digest, nonce, wire = row
    draft = _draft(db, context, paused)
    if draft is None or draft.intent.generation != generation:
        raise StoreError("InvalidStore", "Recovery generation lacks its exact draft")
    operation = _at_serial(db, context.operation, serial)
    confirmation = _confirmation(draft)
    action = (
        OperationAction.RECOVER_SAFETY
        if draft.intent.mode is RecoveryMode.RESTORE_SAFETY
        else OperationAction.RECOVER
    )
    if (
        serial != paused + 1
        or operation.progress.action is not action
        or (digest, nonce) != (confirmation.intent.raw, confirmation.nonce)
        or wire != confirmation.encode(draft.intent.repository, draft.intent.workspace)
    ):
        raise StoreError(
            "InvalidStore", "Recovery generation differs from its confirmation"
        )
    return RecoveryGeneration(operation, draft, confirmation)


def _require_pause(db: sqlite3.Connection, context: _Application, serial: int) -> None:
    progress = context.operation.progress
    if (
        progress.serial != serial
        or not _recovery_origin(context, progress.action)
        or db.execute(
            "SELECT 1 FROM restore_materialized WHERE operation=?",
            (context.operation.identity.raw,),
        ).fetchone()
    ):
        raise StoreError("Stale", "Recovery needs the exact pause before Materialized")
    if serial == MAX_SERIAL:
        raise StoreError("Exhausted", "restore operation event serial exhausted")
    context.check_recovery_space()


def _latest_generation(db: sqlite3.Connection, context: _Application) -> int:
    row = db.execute(
        """SELECT generation FROM restore_recovery_generation
           WHERE operation=? ORDER BY generation DESC LIMIT 1""",
        (context.operation.identity.raw,),
    ).fetchone()
    return 0 if row is None else row[0]


def _prior_evidence(
    db: sqlite3.Connection, context: _Application, number: int
) -> tuple[tuple[_ProofRow, ...], tuple[bytes, ...]]:
    pairs = tuple(
        _ProofRow(*row)
        for row in db.execute(
            """SELECT ordinal,serial,digest,state,observation,wire FROM restore_applied_pair
               WHERE operation=? ORDER BY ordinal""",
            (context.operation.identity.raw,),
        )
    )
    earlier = tuple(row.digest for row in pairs)
    if number > 1:
        prior = _generation(db, context, number - 1)
        if prior is None:
            raise StoreError("InvalidStore", "missing prior Recovery generation")
        earlier += (prior.draft.intent.identity.raw,)
    return pairs, earlier


def _inputs(
    db: sqlite3.Connection, context: _Application
) -> tuple[int, tuple[_ProofRow, ...], tuple[bytes, ...]]:
    number = _latest_generation(db, context) + 1
    if number > MAX_SERIAL:
        raise StoreError("Exhausted", "restore Recovery generation exhausted")
    pairs, earlier = _prior_evidence(db, context, number)
    return number, pairs, earlier


def _verify_recovery_pins(
    metadata: _AttachmentMetadata,
    context: _Application,
    draft: RecoveryDraft,
    number: int,
    pairs: tuple[_ProofRow, ...],
    earlier: tuple[bytes, ...],
) -> tuple[bytes, bytes]:
    intent = draft.intent
    if intent.generation != number or intent.evidence != tuple(
        sorted(
            (
                *earlier,
                draft.stage_digest,
                *(stage.digest for stage in draft.retained_stages),
            )
        )
    ):
        raise StoreError("Stale", "Recovery evidence chain changed")
    _verify_closures(metadata, context, pairs)
    metadata._verify(intent.result)
    if draft.observed_state != intent.result:
        metadata._verify(draft.observed_state)
    metadata._verify(draft.stage_state)
    live_wire = _read_evidence(metadata, draft.observation)
    retained_wire = _read_evidence(metadata, draft.stage_evidence)
    if (
        _digest(b"observation", b"v2", live_wire) != intent.observation
        or stage_digest(retained_wire) != draft.stage_digest
    ):
        raise StoreError(
            "InvalidStore", "Recovery evidence differs from its pinned digest"
        )
    return live_wire, retained_wire


def _requalify(
    metadata: _AttachmentMetadata,
    context: _Application,
    draft: RecoveryDraft,
    number: int,
    pairs: tuple[_ProofRow, ...],
    earlier: tuple[bytes, ...],
    *,
    sync: bool = False,
) -> bytes:
    live_wire, retained_wire = _verify_recovery_pins(
        metadata, context, draft, number, pairs, earlier
    )
    stored = decode_observation(live_wire, compact=context.inputs.compact_observation)
    keys = verify_numbered_stages(metadata, context, draft.retained_stages, sync=sync)
    with survey_recovery(
        metadata,
        context,
        sync=sync,
        numbered_keys=keys,
        allow_rebind=number == 1 and draft.intent.mode is RecoveryMode.KEEP_CURRENT,
    ) as fresh:
        observed = decode_observation(
            fresh.observation, compact=context.inputs.compact_observation
        )
        if (
            fresh.stage.snapshot != draft.stage_state
            or fresh.stage_evidence != retained_wire
        ):
            raise _RecoveryObservationChanged(
                PauseReason.RETENTION_UNVERIFIED,
                "Recovery retained observation changed",
            )
        if (
            fresh.observed != draft.observed_state
            or observed[:6] != stored[:6]
            or observed[9:] != stored[9:]
        ):
            raise _RecoveryObservationChanged(
                PauseReason.TARGET_UNVERIFIED, "Recovery live observation changed"
            )
        verify_numbered_stages(metadata, context, draft.retained_stages)
        return fresh.observation


class RestoreRecoveryReader(RestoreCancelledReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _RecoveryReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_recovery_intent(
        self, space: WorkspaceId, key: bytes, paused_serial: int
    ) -> RecoveryDraft | None:
        _workspace_id(space)
        _key(key)
        _expected_serial(paused_serial)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            context = _lookup(metadata, db, space, key)
            return None if context is None else _draft(db, context, paused_serial)

    def inspect_recovery_generation(
        self, space: WorkspaceId, key: bytes, generation: int
    ) -> RecoveryGeneration | None:
        _workspace_id(space)
        _key(key)
        _expected_serial(generation)
        if generation == 0:
            raise ValueError("explicit Recovery starts at generation 1")
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            context = _lookup(metadata, db, space, key)
            return None if context is None else _generation(db, context, generation)

    def read_recovery_tree(
        self,
        space: WorkspaceId,
        key: bytes,
        paused_serial: int,
        *,
        earlier_stage: bool = False,
        retained_generation: int | None = None,
        max_file_bytes: int = 0,
    ) -> dict[tuple[bytes, ...], content.Entry]:
        """Read the pinned live tree or a retained stage from a proposal."""
        _workspace_id(space)
        _key(key)
        _expected_serial(paused_serial)
        if retained_generation is not None:
            _expected_serial(retained_generation)
            if retained_generation == 0 or earlier_stage:
                raise ValueError("choose one positive numbered retained generation")
        metadata = self._metadata
        with metadata._reader():
            with metadata._connection() as db:
                context = _lookup(metadata, db, space, key)
                value = None if context is None else _draft(db, context, paused_serial)
            if value is None:
                raise ContentError(Code.UNAVAILABLE, "Recovery proposal not found")
            root = value.stage_state if earlier_stage else value.observed_state
            if retained_generation is not None:
                for stage in value.retained_stages:
                    if stage.generation == retained_generation:
                        root = stage.state
                        break
                else:
                    raise ContentError(
                        Code.UNAVAILABLE, "numbered Recovery stage not found"
                    )
            return metadata._tree(root, max_file_bytes=max_file_bytes)


class RestoreRecoveryStore(RestoreCancelledStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _RecoveryWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_RecoveryWriterMetadata.open(path, repository, timeout=timeout))

    def prepare_recovery(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RecoveryDraft:
        """Pin an immutable Recovery proposal under the original pause."""
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                existing = _draft(db, context, expected_serial)
                if existing is None:
                    _require_pause(db, context, expected_serial)
                    number, pairs, earlier = _inputs(db, context)
                    prior_stages = prior_numbered_stages(db, context, number)
            if existing is not None:
                if existing.intent.mode is not RecoveryMode.KEEP_CURRENT:
                    raise StoreError(
                        "RequestMismatch",
                        "original pause names a different Recovery mode",
                    )
                self._seal_replay()
                return existing

            _verify_closures(metadata, context, pairs)
            numbered = capture_numbered_stages(metadata, context, prior_stages)
            retained = numbered.stages
            with survey_recovery(
                metadata,
                context,
                numbered_keys=numbered.retained_keys,
                pending_originals=numbered.pending_originals,
                allow_rebind=number == 1,
            ) as survey:
                digest = stage_digest(survey.stage_evidence)
                intent = RecoveryIntent(
                    metadata.repository,
                    space,
                    context.operation.identity,
                    number,
                    context.prepared.staged.identity,
                    expected_serial,
                    survey.observation_digest,
                    context.inputs.checkpoint.working,
                    survey.observed,
                    tuple(
                        sorted(
                            (*earlier, digest, *(stage.digest for stage in retained))
                        )
                    ),
                    os.urandom(16),
                )
                metadata._publish(survey.observed, survey.live.resolve)
                metadata._publish(survey.stage.snapshot, survey.stage.resolve)
                draft = RecoveryDraft(
                    intent,
                    _publish_observation(metadata, survey.observation),
                    survey.stage.snapshot,
                    _publish_observation(metadata, survey.stage_evidence),
                    digest,
                    retained_stages=retained,
                )
            verify_numbered_stages(metadata, context, retained)
            metadata._event("restore-recovery-observed")
            with metadata._transaction("restore-recovery-draft") as db:
                _equal(metadata, db, space, key, context)
                db.execute(
                    """INSERT INTO restore_recovery_intent(
                           operation,paused_serial,generation,plan,digest,observed,safety,
                           observation_digest,observation,stage_state,stage_digest,stage_evidence,
                           nonce,wire) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    _projection(draft),
                )
                _save_numbered_stages(db, draft)
            return draft

    def begin_recovery(
        self,
        space: WorkspaceId,
        *,
        key: bytes,
        expected_serial: int,
        confirmation: RecoveryConfirmation,
    ) -> RecoveryGeneration:
        """Admit the exact confirmed proposal after a fresh read-only verification."""
        _key(key)
        _expected_serial(expected_serial)
        if type(confirmation) is not RecoveryConfirmation:
            raise TypeError("explicit RecoveryConfirmation required")
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                draft = _draft(db, context, expected_serial)
                if (
                    draft is None
                    or draft.intent.mode is not RecoveryMode.KEEP_CURRENT
                    or _confirmation(draft) != confirmation
                ):
                    raise StoreError(
                        "RequestMismatch",
                        "confirmation differs from the original Recovery intent",
                    )
                existing = _generation(db, context, confirmation.generation)
                if existing is None:
                    _require_pause(db, context, expected_serial)
                    number, pairs, earlier = _inputs(db, context)
            if existing is not None:
                if existing.confirmation != confirmation:
                    raise StoreError(
                        "Stale", "original pause has a different confirmed Recovery"
                    )
                self._seal_replay()
                return existing

            outcome = _event(context, OperationAction.RECOVER, OperationPhase.RECOVERY)
            _requalify(metadata, context, draft, number, pairs, earlier)
            with metadata._transaction("restore-recovery") as db:
                _equal(metadata, db, space, key, context)
                db.execute(
                    "INSERT INTO restore_recovery_generation VALUES(?,?,?,?,?,?,?)",
                    (
                        outcome.identity.raw,
                        confirmation.generation,
                        outcome.progress.serial,
                        expected_serial,
                        confirmation.intent.raw,
                        confirmation.nonce,
                        confirmation.encode(metadata.repository, space),
                    ),
                )
                _append(db, outcome)
            return RecoveryGeneration(outcome, draft, confirmation)

    def _check_recovery_pause(
        self, db: sqlite3.Connection, context: _Application
    ) -> None:
        pass

    def pause_recovery(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        """Pause an admitted generation or set aside a stale paused proposal."""
        _key(key)
        _expected_serial(expected_serial)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                current = context.operation
                replay = (
                    _at_serial(db, current, expected_serial + 1)
                    if expected_serial < current.progress.serial
                    else None
                )
                if replay is None and (
                    current.progress.serial != expected_serial
                    or (
                        current.progress.phase is not OperationPhase.RECOVERY
                        and _draft(db, context, expected_serial) is None
                    )
                ):
                    raise StoreError(
                        "Stale",
                        "pause needs the exact active Recovery or paused proposal",
                    )
                if replay is None:
                    self._check_recovery_pause(db, context)
            if replay is not None:
                if replay.progress.action is not OperationAction.RECOVERY_PAUSE:
                    raise StoreError(
                        "Stale", "original serial has a different transition"
                    )
                self._seal_replay()
                return replay
            outcome = _event(
                context,
                OperationAction.RECOVERY_PAUSE,
                OperationPhase.PAUSED,
                PauseReason.RECOVERY_REQUESTED,
            )
            with metadata._transaction("restore-recovery") as db:
                _equal(metadata, db, space, key, context)
                _append(db, outcome)
            return outcome
