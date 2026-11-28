"""Verify final Keep current retention and release the original Space owner."""

import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Self

from . import codec, restore_keep_done_schema
from .attachment_reader import _AttachmentMetadata
from .detached_store import SpaceState
from .errors import ContentError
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
from .restore_committed_store import CommitResult
from .restore_completed_store import CompletionReceipt, CompletionResult
from .restore_keep_current_store import _KeepRow, _load, _record
from .restore_keep_switched_store import (
    RestoreKeepSwitchedReader,
    RestoreKeepSwitchedStore,
    _KeepSwitchedReaderMetadata,
    _KeepSwitchedWriterMetadata,
    _read_switch,
    _select,
)
from .restore_materialized_store import _event, _reason
from .restore_numbered_retention import verify_numbered_stages
from .restore_operation_progress import OperationAction, OperationPhase
from .restore_operation_store import RestoreOperation, _append, _at_serial
from .restore_prepared_store import _expected_serial
from .restore_recovery_native import stage_digest, verify_recovery_retention
from .restore_recovery_store import (
    RecoveryGeneration,
    _prior_evidence,
    _verify_recovery_pins,
)

_DONE = OperationAction.RECOVERY_COMPLETE
_PAUSE = OperationAction.RECOVERY_COMPLETE_PAUSE
_RESUME = OperationAction.RECOVERY_COMPLETE_RESUME

_CONTENT_ROLES = frozenset(
    (
        "pair-observation",
        "materialized-observation",
        "recovery-observation",
        "recovery-stage-evidence",
        "keep-current-observation",
        "safety-stage-evidence",
    )
)
_STATE_ROLES = frozenset(
    (
        "baseline",
        "target",
        "working",
        "pair-state",
        "retained",
        "recovery-live",
        "recovery-stage",
        "safety-stage",
    )
)


class _KeepDoneReaderMetadata(_KeepSwitchedReaderMetadata):
    profile = restore_keep_done_schema.PROFILE
    _marker_prefix = restore_keep_done_schema.MARKER
    _expected_schema = staticmethod(restore_keep_done_schema.expected_schema)


class _KeepDoneWriterMetadata(_KeepSwitchedWriterMetadata):
    profile = restore_keep_done_schema.PROFILE
    _marker_prefix = restore_keep_done_schema.MARKER
    _expected_schema = staticmethod(restore_keep_done_schema.expected_schema)
    _install_schema = staticmethod(restore_keep_done_schema.install)


def _final_scope(
    context: _Application,
    proof: _KeepRow,
    confirmed: RecoveryGeneration,
    switched: CommitResult,
    serial: int,
) -> tuple[int, int, int, bytes, bytes, bytes]:
    return (
        proof.generation,
        serial,
        switched.operation.progress.serial,
        codec.encode(context.prepared.staged.stage.value()),
        proof.retained,
        confirmed.draft.stage_digest,
    )


def _read_done(
    db: sqlite3.Connection,
    context: _Application,
    proof: _KeepRow,
    confirmed: RecoveryGeneration,
    switched: CommitResult | None,
) -> CompletionResult | None:
    op = context.operation
    row = db.execute(
        """SELECT generation,serial,committed_serial,stage,retained,prior_digest
           FROM restore_keep_completed WHERE operation=?""",
        (op.identity.raw,),
    ).fetchone()
    if row is None:
        if op.progress.action is _DONE:
            raise StoreError(
                "InvalidStore", "Keep current Done lacks its final retention"
            )
        return None
    if (
        op.progress.action is not _DONE
        or switched is None
        or switched.receipt is None
        or row != _final_scope(context, proof, confirmed, switched, op.progress.serial)
        or _at_serial(db, op, op.progress.serial - 1).progress.action
        not in (
            OperationAction.RECOVERY_COMMIT,
            _RESUME,
        )
    ):
        raise StoreError(
            "InvalidStore", "Keep current final retention differs from the exact switch"
        )
    return CompletionResult(
        op,
        CompletionReceipt(
            switched.receipt, context.prepared.staged.stage, SnapshotId(proof.retained)
        ),
    )


def _pins(
    db: sqlite3.Connection, context: _Application
) -> tuple[tuple[str, bytes], ...]:
    return tuple(
        db.execute(
            """SELECT role,root FROM restore_operation_root
               WHERE operation=? ORDER BY role,root""",
            (context.operation.identity.raw,),
        )
    )


def _verify_pin_roots(
    metadata: _AttachmentMetadata,
    roots: tuple[tuple[str, bytes], ...],
    states: set[bytes],
    contents: set[bytes],
) -> None:
    for role, raw in roots:
        if role in _STATE_ROLES:
            if raw not in states:
                metadata._verify(SnapshotId(raw))
                states.add(raw)
        elif role in _CONTENT_ROLES:
            if raw not in contents:
                _read_evidence(metadata, ContentId(raw))
                contents.add(raw)
        else:
            raise StoreError("InvalidStore", "unknown restore retention role")


def _verify(
    metadata: _AttachmentMetadata,
    context: _Application,
    proof: _KeepRow,
    confirmed: RecoveryGeneration,
    switched: CommitResult,
    pairs: tuple[_ProofRow, ...],
    earlier: tuple[bytes, ...],
    roots: tuple[tuple[str, bytes], ...],
) -> bytes:
    receipt = switched.receipt
    assert receipt is not None
    if context.state != SpaceState(
        context.state.workspace,
        receipt.version,
        receipt.target.identity,
        _select(context, proof).next_sequence,
    ):
        raise StoreError(
            "Stale", "Switched Space changed before Keep current retention"
        )
    draft = confirmed.draft
    _load(metadata, context, proof, confirmed)
    _, historical = _verify_recovery_pins(
        metadata, context, draft, proof.generation, pairs, earlier
    )
    # The proofs above already checked these closures and their control bindings.
    checkpoint = context.inputs.checkpoint
    states = {
        root.raw
        for root in (checkpoint.baseline, checkpoint.target, checkpoint.working)
    }
    states.update((proof.state, proof.retained, *(pair.state for pair in pairs)))
    contents = {proof.observation, draft.observation.raw, draft.stage_evidence.raw}
    contents.update(pair.observation for pair in pairs)
    _verify_pin_roots(metadata, roots, states, contents)
    verify_numbered_stages(metadata, context, draft.retained_stages, sync=True)
    final = verify_recovery_retention(
        metadata,
        context,
        draft.stage_state,
        historical,
        allow_rebind=proof.generation == 1,
    )
    verify_numbered_stages(metadata, context, draft.retained_stages)
    return final


class RestoreKeepDoneReader(RestoreKeepSwitchedReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _KeepDoneReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_completed(
        self, space: WorkspaceId, key: bytes
    ) -> CompletionResult | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            context = _lookup(metadata, db, space, key)
            if context is None:
                return None
            record = _record(db, context)
            if record is not None:
                proof, confirmed = record
                switched = _read_switch(metadata, db, context, proof)
                return _read_done(db, context, proof, confirmed, switched)
        return super().inspect_completed(space, key)


class RestoreKeepDoneStore(RestoreKeepSwitchedStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _KeepDoneWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_KeepDoneWriterMetadata.open(path, repository, timeout=timeout))

    def complete_restore(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> CompletionResult:
        _expected_serial(expected_serial)
        if self._uses_keep_proof(space, key):
            return self._complete_keep(space, key, expected_serial, resume=False)
        return super().complete_restore(space, key=key, expected_serial=expected_serial)

    def resume_completion(
        self, space: WorkspaceId, *, key: bytes, expected_serial: int
    ) -> RestoreOperation:
        _expected_serial(expected_serial)
        if self._uses_keep_proof(space, key):
            return self._complete_keep(
                space, key, expected_serial, resume=True
            ).operation
        return super().resume_completion(
            space, key=key, expected_serial=expected_serial
        )

    def _complete_keep(
        self, space: WorkspaceId, key: bytes, expected_serial: int, *, resume: bool
    ) -> CompletionResult:
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                context = _required(metadata, db, space, key)
                current = context.operation
                record = _record(db, context)
                if record is None:
                    raise StoreError(
                        "Stale", "Done needs a verified Keep current proof"
                    )
                proof, confirmed = record
                switched = _read_switch(metadata, db, context, proof)
                published = _read_done(db, context, proof, confirmed, switched)
                replay = (
                    _at_serial(db, current, expected_serial + 1)
                    if expected_serial < current.progress.serial
                    else None
                )
                if replay is None:
                    allowed = (
                        (_PAUSE,)
                        if resume
                        else (OperationAction.RECOVERY_COMMIT, _RESUME)
                    )
                    if (
                        current.progress.serial != expected_serial
                        or current.progress.action not in allowed
                    ):
                        raise StoreError(
                            "Stale",
                            "Done needs the exact Keep current Switched or pause serial",
                        )
                    pairs, earlier = _prior_evidence(db, context, proof.generation)
                    roots = _pins(db, context)
            if replay is not None:
                allowed = (_RESUME,) if resume else (_DONE, _PAUSE)
                if replay.progress.action not in allowed:
                    raise StoreError(
                        "Stale", "original serial has a different transition"
                    )
                self._seal_replay()
                if replay.progress.action is _DONE:
                    assert published is not None
                    return published
                return CompletionResult(replay, None)

            assert switched is not None and switched.receipt is not None
            outcome = _event(
                context,
                _RESUME if resume else _DONE,
                OperationPhase.COMMITTED if resume else OperationPhase.COMPLETED,
            )
            retention = None
            try:
                evidence = _verify(
                    metadata, context, proof, confirmed, switched, pairs, earlier, roots
                )
                if not resume:
                    retention = (
                        _publish_observation(metadata, evidence),
                        stage_digest(evidence),
                    )
            except (StoreError, ContentError, OSError) as error:
                if resume:
                    raise
                outcome = _event(context, _PAUSE, OperationPhase.PAUSED, _reason(error))

            with metadata._transaction("restore-keep-done") as db:
                _equal(metadata, db, space, key, context)
                if (
                    _record(db, context) != record
                    or _read_switch(metadata, db, context, proof) != switched
                    or _pins(db, context) != roots
                ):
                    raise StoreError(
                        "Stale", "Keep current switch or pins changed before Done"
                    )
                if retention is not None:
                    identity, digest = retention
                    db.execute(
                        "INSERT INTO restore_keep_completed VALUES(?,?,?,?,?,?,?,?,?)",
                        (
                            current.identity.raw,
                            *_final_scope(
                                context,
                                proof,
                                confirmed,
                                switched,
                                outcome.progress.serial,
                            ),
                            identity.raw,
                            digest,
                        ),
                    )
                _append(db, outcome)
                if retention is None:
                    return CompletionResult(outcome, None)
                published = _read_done(
                    db, replace(context, operation=outcome), proof, confirmed, switched
                )
                if (
                    published is None
                    or metadata._state(db, space) != context.state
                    or db.execute(
                        "SELECT 1 FROM restore_active_owner WHERE space=?", (space.raw,)
                    ).fetchone()
                    is not None
                ):
                    raise StoreError(
                        "InvalidStore",
                        "Keep current terminal proof and Space release differ",
                    )
                return published
