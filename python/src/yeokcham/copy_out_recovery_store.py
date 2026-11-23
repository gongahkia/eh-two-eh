"""Preview and explicitly confirm safe Recovery under a paused copy-out Plan."""

import hashlib
import os
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, Self, cast

from . import _attachment_linux as native
from . import codec
from . import copy_out_recovery_schema as schema
from . import observation as obs
from .attachment_control import AttachmentBinding, _component
from .attachment_writer import _native_errors
from .copy_out_applying_store import (
    ApplyingCopyOut,
    PausedCopyOut,
    _exact_plan,
    _read_applying,
    _read_publication,
    _request,
)
from .copy_out_cleanup_store import (
    CopyOutCleanupReader,
    CopyOutCleanupStore,
    _CleanupReaderMetadata,
    _CleanupWriterMetadata,
    _completed_input,
)
from .copy_out_completed_store import (
    CompletedCopyOut,
    PausedCopyOutCompletion,
    PausedCopyOutResult,
    _read_completed,
    _read_result,
)
from .copy_out_materialized_store import (
    PausedCopyOutMaterialization,
    _read_materialized,
)
from .copy_out_plan import CopyOutPlan, CopyOutPlanId
from .copy_out_plan_store import RecordedCopyOutPlan, _avoid_recorded_roots
from .copy_out_plan_store import _lookup as _lookup_plan
from .copy_out_publish_native import CopyOutPublisher
from .copy_out_stage_native import PrivateCopyOutStage
from .copy_out_stage_store import StagedCopyOut
from .errors import Code, ContentError
from .identities import Identity, RepositoryId, WorkspaceId
from .object_files import StoreError
from .private_store import _key, _workspace_id
from .restore_stage import load_copy_out_state

Phase = Literal["publication", "materialization", "result", "completion"]
Mode = Literal["stage", "installed", "retention"]


class CopyOutRecoveryId(Identity):
    """Identity of one exact copy-out Recovery intent."""


@dataclass(frozen=True)
class CopyOutRecoveryIntent:
    plan: CopyOutPlanId
    generation: int
    phase: Phase
    mode: Mode
    placement: CopyOutPlan
    evidence: bytes | None

    @property
    def identity(self) -> CopyOutRecoveryId:
        wire = codec.encode(
            [
                self.plan.raw,
                self.generation,
                self.phase,
                self.mode,
                self.placement.encode(),
                self.evidence,
            ]
        )
        return CopyOutRecoveryId(
            hashlib.sha256(b"yeokcham/copy-out-recovery/v1\0" + wire).digest()
        )


@dataclass(frozen=True)
class RecoveredCopyOut:
    intent: CopyOutRecoveryIntent
    completed: CompletedCopyOut


class _RecoveryReaderMetadata(_CleanupReaderMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)


class _RecoveryWriterMetadata(_CleanupWriterMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)


def _pause(
    db: sqlite3.Connection, recorded: RecordedCopyOutPlan
) -> tuple[ApplyingCopyOut, Phase]:
    applying = _read_applying(db, recorded)
    if applying is not None:
        publication = _read_publication(db, applying)
        if isinstance(publication, PausedCopyOut):
            return applying, "publication"
        if publication is not None:
            materialized = _read_materialized(db, publication)
            if isinstance(materialized, PausedCopyOutMaterialization):
                return applying, "materialization"
            if materialized is not None:
                result = _read_result(db, materialized)
                if isinstance(result, PausedCopyOutResult):
                    return applying, "result"
                if result is not None and isinstance(
                    _read_completed(db, result), PausedCopyOutCompletion
                ):
                    return applying, "completion"
    raise ContentError(Code.UNAVAILABLE, "copy-out Recovery needs a recorded pause")


def _intent(
    db: sqlite3.Connection, recorded: RecordedCopyOutPlan, generation: int | None = None
) -> CopyOutRecoveryIntent | None:
    where = "plan=?" if generation is None else "plan=? AND generation=?"
    args = (
        (recorded.identity.raw,)
        if generation is None
        else (recorded.identity.raw, generation)
    )
    row = db.execute(
        "SELECT generation,id,phase,mode,placement,evidence FROM copy_out_recovery "
        f"WHERE {where} ORDER BY generation DESC LIMIT 1",
        args,
    ).fetchone()
    if row is None:
        return None
    number, identity, phase, mode, wire, evidence = row
    try:
        placement = CopyOutPlan.decode(wire)
        baseline = recorded.plan
        value = CopyOutRecoveryIntent(
            recorded.identity,
            number,
            cast(Phase, phase),
            cast(Mode, mode),
            placement,
            evidence,
        )
        if (
            value.identity.raw != identity
            or placement
            != replace(baseline, parent=placement.parent, leaf=placement.leaf)
            or (mode in ("stage", "retention") and placement != baseline)
        ):
            raise StoreError(
                "InvalidStore", "copy-out Recovery intent projection changed"
            )
    except ContentError as error:
        raise StoreError(
            "InvalidStore", "invalid copy-out Recovery placement"
        ) from error
    return value


def _recovered(
    db: sqlite3.Connection, recorded: RecordedCopyOutPlan
) -> RecoveredCopyOut | None:
    row = db.execute(
        "SELECT generation,id FROM copy_out_recovered WHERE plan=?",
        (recorded.identity.raw,),
    ).fetchone()
    if row is None:
        return None
    intent = _intent(db, recorded, row[0])
    done = _completed_input(db, recorded)
    if intent is None or intent.identity.raw != row[1] or done is None:
        raise StoreError(
            "InvalidStore", "copy-out Recovery receipt lacks its exact authority"
        )
    return RecoveredCopyOut(intent, done)


class CopyOutRecoveryReader(CopyOutCleanupReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _RecoveryReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def inspect_copy_out_recovery(
        self, space: WorkspaceId, key: bytes
    ) -> CopyOutRecoveryIntent | RecoveredCopyOut | None:
        _workspace_id(space)
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            metadata._state(db, space)
            recorded = _lookup_plan(metadata, db, space, key)
            if recorded is None:
                return None
            return _recovered(db, recorded) or _intent(db, recorded)


class CopyOutRecoveryStore(CopyOutCleanupStore):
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

    def _copy_out_cleanup_plan(
        self, db: sqlite3.Connection, recorded: RecordedCopyOutPlan
    ) -> CopyOutPlan:
        recovered = _recovered(db, recorded)
        return recorded.plan if recovered is None else recovered.intent.placement

    def _recovery_placement(
        self, baseline: CopyOutPlan, raw: bytes | None
    ) -> CopyOutPlan:
        if raw is None:
            return baseline
        with _native_errors():
            parts = obs._components(raw)
            leaf = _component(parts[-1], first=True)
            if len(parts) < 2:
                raise StoreError(
                    "RecoveryRequired", "copy-out needs a parent below /home"
                )
            metadata = self._metadata
            with obs._binding(parts[:-1], metadata._protected_directories()) as chain:
                boot = native.boot_id()
                parent = AttachmentBinding(
                    parts[:-1], tuple(native._key(fd, boot) for fd in chain[1:])
                )
        return replace(baseline, parent=parent, leaf=leaf)

    def _scope(self, placement: CopyOutPlan) -> None:
        with self._metadata._connection() as db:
            _avoid_recorded_roots(db, placement.parent)

    def _staged_evidence(
        self, staged: StagedCopyOut, publisher: CopyOutPublisher
    ) -> bytes:
        with (
            _native_errors(),
            publisher._staging(staged.binding) as (_, stage),
            publisher._destination(publisher._protected()) as destination,
        ):
            if native._present(destination, publisher.plan.leaf):
                raise StoreError(
                    "DestinationExists", "copy-out destination is occupied"
                )
            private = PrivateCopyOutStage(
                self._metadata._files,
                publisher.plan,
                staged.claim,
                limits=self._metadata._capture_export_limits,
            )
            current = private.verify(staged.binding, sync=False)
            if current != staged.evidence:
                raise StoreError(
                    "RecoveryRequired", "copy-out stage differs from its seal"
                )
            if not native._present(stage, publisher.leaf):
                raise StoreError("RecoveryRequired", "sealed copy-out stage is absent")
            return current

    def _sample(
        self, staged: StagedCopyOut, phase: Phase, placement: CopyOutPlan
    ) -> tuple[Mode, bytes | None]:
        load_copy_out_state(
            placement.target_state,
            self._metadata._files.read,
            limits=self._metadata._capture_export_limits,
        )
        if phase == "completion":
            return "retention", None
        self._scope(placement)
        publisher = CopyOutPublisher(
            self._metadata._files,
            placement,
            staged.claim,
            limits=self._metadata._capture_export_limits,
        )
        if phase == "result":
            publisher.verify_placement(staged.binding)
            return "installed", None
        if phase == "publication" and placement == staged.recorded.plan:
            with _native_errors(), publisher._staging(staged.binding) as (_, stage):
                present = native._present(stage, publisher.leaf)
            if present:
                return "stage", self._staged_evidence(staged, publisher)
        return "installed", publisher.verify_installed(staged.binding, sync=False)

    def prepare_copy_out_recovery(
        self,
        space: WorkspaceId,
        *,
        key: bytes,
        plan: CopyOutPlanId,
        after: int = 0,
        destination: Path | bytes | None = None,
    ) -> CopyOutRecoveryIntent:
        """Record the next Recovery preview for an exact stage or supplied installed root."""
        _request(space, key, plan)
        if type(after) is not int or not 0 <= after < 2**63 - 1:
            raise ValueError("invalid Recovery generation")
        if destination is not None and not isinstance(destination, (Path, bytes)):
            raise TypeError("Recovery destination must be a Path or raw bytes")
        raw = None if destination is None else os.fsencode(destination)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                recorded = _exact_plan(_lookup_plan(metadata, db, space, key), plan)
                retry = _intent(db, recorded, after + 1)
                if retry is None:
                    applying, phase = _pause(db, recorded)
                    last = _intent(db, recorded)
                    if after != (0 if last is None else last.generation):
                        raise StoreError(
                            "Stale", "copy-out Recovery generation changed"
                        )
            if retry is not None:
                if retry.placement.destination != (
                    recorded.plan.destination if raw is None else raw
                ):
                    raise StoreError("RequestMismatch", "Recovery destination changed")
                self._seal_replay()
                return retry

            if phase == "completion" and raw is not None:
                raise StoreError(
                    "RequestMismatch", "completion Recovery uses retained inputs only"
                )
            placement = self._recovery_placement(recorded.plan, raw)
            mode, evidence = self._sample(applying.prepared.staged, phase, placement)
            intent = CopyOutRecoveryIntent(
                plan, after + 1, phase, mode, placement, evidence
            )
            with metadata._transaction("copy-out-recovery-intent") as db:
                if (
                    _lookup_plan(metadata, db, space, key) != recorded
                    or _pause(db, recorded) != (applying, phase)
                    or _intent(db, recorded) != last
                ):
                    raise StoreError("Stale", "copy-out Recovery context changed")
                if phase != "completion":
                    _avoid_recorded_roots(db, placement.parent)
                db.execute(
                    "INSERT INTO copy_out_recovery VALUES(?,?,?,?,?,?,?)",
                    (
                        plan.raw,
                        intent.generation,
                        intent.identity.raw,
                        phase,
                        mode,
                        placement.encode(),
                        evidence,
                    ),
                )
            return intent

    def recover_copy_out(
        self,
        space: WorkspaceId,
        *,
        key: bytes,
        plan: CopyOutPlanId,
        intent: CopyOutRecoveryId,
    ) -> RecoveredCopyOut:
        """Confirm the exact preview and resume the same operation without adopting other data."""
        _request(space, key, plan)
        if type(intent) is not CopyOutRecoveryId:
            raise TypeError("exact CopyOutRecoveryId required")
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                recorded = _exact_plan(_lookup_plan(metadata, db, space, key), plan)
                current = _intent(db, recorded)
                if current is None or current.identity != intent:
                    raise StoreError(
                        "RequestMismatch", "Recovery needs its latest exact intent"
                    )
                outcome = _recovered(db, recorded)
                confirmed = db.execute(
                    "SELECT id FROM copy_out_recovery_confirmation WHERE plan=? AND generation=?",
                    (plan.raw, current.generation),
                ).fetchone()
                if confirmed is not None and confirmed != (intent.raw,):
                    raise StoreError(
                        "InvalidStore", "Recovery confirmation differs from intent"
                    )
                if outcome is None:
                    applying, phase = _pause(db, recorded)
                    if phase != current.phase:
                        raise StoreError("Stale", "copy-out pause changed")
            if outcome is not None:
                self._seal_replay()
                return outcome

            staged = applying.prepared.staged
            placement = current.placement
            if confirmed is None:
                if self._sample(staged, phase, placement) != (
                    current.mode,
                    current.evidence,
                ):
                    raise StoreError("Stale", "copy-out Recovery evidence changed")
                with metadata._transaction("copy-out-recovery-confirmation") as db:
                    if _intent(db, recorded) != current or _pause(db, recorded) != (
                        applying,
                        phase,
                    ):
                        raise StoreError("Stale", "copy-out Recovery authority changed")
                    if phase != "completion":
                        _avoid_recorded_roots(db, placement.parent)
                    db.execute(
                        "INSERT INTO copy_out_recovery_confirmation VALUES(?,?,?)",
                        (plan.raw, current.generation, intent.raw),
                    )
            else:
                self._seal_replay()

            publication, materialized = self._resume_recovery(staged, current)
            metadata._event("copy-out-recovery-inputs-verified")
            with metadata._transaction("copy-out-recovered") as db:
                if (
                    _lookup_plan(metadata, db, space, key) != recorded
                    or _intent(db, recorded) != current
                    or _pause(db, recorded) != (applying, phase)
                ):
                    raise StoreError("Stale", "copy-out Recovery context changed")
                if phase != "completion":
                    _avoid_recorded_roots(db, placement.parent)
                db.execute(
                    "INSERT INTO copy_out_recovered VALUES(?,?,?,?,?)",
                    (
                        plan.raw,
                        current.generation,
                        intent.raw,
                        publication,
                        materialized,
                    ),
                )
                result = _recovered(db, recorded)
                if result is None:
                    raise StoreError(
                        "InvalidStore", "Recovery did not record its exact result"
                    )
            return result

    def _resume_recovery(
        self, staged: StagedCopyOut, intent: CopyOutRecoveryIntent
    ) -> tuple[bytes | None, bytes | None]:
        placement = intent.placement
        if intent.phase in ("result", "completion"):
            self._sample(staged, intent.phase, placement)
            return None, None

        self._scope(placement)
        load_copy_out_state(
            placement.target_state,
            self._metadata._files.read,
            limits=self._metadata._capture_export_limits,
        )
        publisher = CopyOutPublisher(
            self._metadata._files,
            placement,
            staged.claim,
            limits=self._metadata._capture_export_limits,
        )
        if intent.mode == "stage":
            assert intent.evidence is not None
            published = publisher.publish(staged.binding, intent.evidence)
            materialized = publisher.verify_installed(staged.binding, sync=True)
            return published, materialized

        materialized = publisher.verify_installed(staged.binding, sync=True)
        if materialized != intent.evidence:
            raise StoreError("Stale", "copy-out Recovery evidence changed during sync")
        return (materialized if intent.phase == "publication" else None), materialized
