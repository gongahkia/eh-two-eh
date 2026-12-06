"""Re-authorize managed observation of the same enrolled Btrfs objects."""

import hashlib
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self

from . import _attachment_linux as native
from . import _observation_linux as linux
from . import codec, rebound_restore_schema
from . import managed_rebind_schema as schema
from . import observation as obs
from .attachment_control import AttachmentSealId, NativeKey
from .attachment_reader import AttachmentEvidence, RecordedPhase, _AttachmentMetadata
from .attachment_writer import _native_errors
from .identities import Identity, RepositoryId, WorkspaceId
from .managed_capture import (
    ManagedCaptureReader,
    ManagedCaptureStore,
    _capture_inputs,
    _ManagedReaderMetadata,
    _ManagedWriterMetadata,
)
from .object_files import StoreError, private_stat
from .private_store import _key
from .restore_applying_store import _Application
from .restore_prepared_store import _private_stage
from .restore_staged_plan import StageInputs

Scope = tuple[bytes, bytes, int, int]
Volume = tuple[bytes, bytes]
_DOMAIN = b"yeokcham/managed-rebind-plan/v1\0"
_BOOT_KEY = b"yeokcham/boot-rebind/v1\0"


class RebindPlanId(Identity):
    pass


@dataclass(frozen=True)
class RebindPlan:
    identity: RebindPlanId
    generation: int
    scope: Scope


@dataclass(frozen=True)
class RebindStatus:
    enrolled: bool
    active: RebindPlan | None
    placement: native.Placement


class _ReaderMetadata(_ManagedReaderMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)


class _WriterMetadata(_ManagedWriterMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)

    def _require_in_place_binding(
        self, db: sqlite3.Connection, space: WorkspaceId, rebind: bytes | None
    ) -> None:
        if (
            db.execute(
                "SELECT 1 FROM rebind_activation WHERE space=? LIMIT 1", (space.raw,)
            ).fetchone()
            is not None
        ):
            raise StoreError(
                "RecoveryRequired",
                "confirmed rebind restricts restore to copy-out",
            )


def _project_key(key: NativeKey, scope: Scope) -> NativeKey:
    return key.in_scope(scope)


def _project(evidence: AttachmentEvidence, scope: Scope) -> AttachmentEvidence:
    # Use a derived native view only for observation. The original controls
    # and marker remain the authority and retain their historical identities.
    seal = evidence.seal
    claim = evidence.claim
    parent = replace(
        claim.parent, keys=tuple(_project_key(key, scope) for key in claim.parent.keys)
    )
    staging = replace(
        claim.staging,
        keys=tuple(_project_key(key, scope) for key in claim.staging.keys),
    )
    return replace(
        evidence,
        claim=replace(
            claim,
            parent=parent,
            staging=staging,
            adopted=None
            if claim.adopted is None
            else _project_key(claim.adopted, scope),
        ),
        seal=None
        if seal is None
        else replace(
            seal,
            root=_project_key(seal.root, scope),
            metadata=_project_key(seal.metadata, scope),
            marker_key=_project_key(seal.marker_key, scope),
        ),
    )


def _sample(
    evidence: AttachmentEvidence,
    protected: frozenset[obs.NativeIdentity],
) -> tuple[Scope, Volume]:
    claim = evidence.claim
    with (
        _native_errors(),
        obs._binding(claim.parent.components, protected) as parent,
        obs._binding(claim.staging.components, protected) as staging,
    ):
        private_stat(parent[-1], directory=True)
        private_stat(staging[-1], directory=True)
        boot = native.boot_id()
        scope = native._key(parent[-1], boot).scope
        projection = _project(evidence, scope)
        seal = projection.seal
        assert seal is not None
        if native._present(staging[-1], claim.token.hex().encode("ascii")):
            raise StoreError("RecoveryRequired", "original staging slot is occupied")
        for fds, expected in (
            (parent[1:], projection.claim.parent.keys),
            (staging[1:], projection.claim.staging.keys),
        ):
            if tuple(native._key(fd, boot) for fd in fds) != expected:
                raise StoreError("RecoveryRequired", "attachment ancestor changed")
        with (
            obs._fd(linux.open_at(parent[-1], claim.leaf, linux.DIRECTORY)) as root,
            native._marker_evidence(
                root, boot, seal, adopted=claim.adopted is not None
            ) as (marker, meta),
        ):
            return scope, native.stable_volume(
                *parent[1:], *staging[1:], root, meta, marker
            )


def _active(
    metadata: _AttachmentMetadata, db: sqlite3.Connection, space: WorkspaceId
) -> AttachmentEvidence:
    evidence = metadata._claim_evidence(db, space)
    if (
        evidence is None
        or evidence.phase is not RecordedPhase.ACTIVATION
        or evidence.seal is None
    ):
        raise StoreError(
            "RecoveryRequired", "rebind needs an active original attachment"
        )
    return evidence


def _volume(db: sqlite3.Connection, evidence: AttachmentEvidence) -> Volume | None:
    row = db.execute(
        "SELECT seal,filesystem,subvolume FROM rebind_enrollment WHERE space=?",
        (evidence.claim.workspace.raw,),
    ).fetchone()
    if row is None:
        return None
    assert evidence.seal is not None
    if row[0] != evidence.seal.identity.raw:
        raise StoreError("InvalidStore", "rebind enrollment seal changed")
    return bytes(row[1]), bytes(row[2])


def _plan(
    evidence: AttachmentEvidence,
    key: bytes,
    generation: int,
    scope: Scope,
    volume: Volume,
) -> RebindPlan:
    assert evidence.seal is not None
    raw = codec.encode(
        [
            1,
            evidence.claim.repository.raw,
            evidence.claim.workspace.raw,
            evidence.seal.identity.raw,
            key,
            generation,
            list(scope),
            list(volume),
        ]
    )
    return RebindPlan(
        RebindPlanId(hashlib.sha256(_DOMAIN + raw).digest()), generation, scope
    )


def _lookup(
    db: sqlite3.Connection,
    evidence: AttachmentEvidence,
    key: bytes,
    volume: Volume,
) -> RebindPlan | None:
    row = db.execute(
        "SELECT id,generation,scope FROM rebind_plan WHERE space=? AND key=?",
        (evidence.claim.workspace.raw, key),
    ).fetchone()
    if row is None:
        return None
    value = codec.decode(row[2], max_bytes=40, max_items=5, max_depth=2)
    if (
        type(value) is not list
        or len(value) != 4
        or type(value[0]) is not bytes
        or len(value[0]) != 16
        or type(value[1]) is not bytes
        or len(value[1]) != 8
        or any(type(n) is not int or not 0 <= n < 2**32 for n in value[2:])
    ):
        raise StoreError("InvalidStore", "invalid rebind native scope")
    boot, mount, major, minor = value
    assert isinstance(boot, bytes) and isinstance(mount, bytes)
    assert isinstance(major, int) and isinstance(minor, int)
    result = _plan(evidence, key, row[1], (boot, mount, major, minor), volume)
    if result.identity.raw != row[0]:
        raise StoreError("InvalidStore", "rebind plan identity changed")
    return result


def _record_plan(
    db: sqlite3.Connection, space: WorkspaceId, key: bytes, plan: RebindPlan
) -> None:
    db.execute(
        "INSERT INTO rebind_plan VALUES(?,?,?,?,?)",
        (
            plan.identity.raw,
            space.raw,
            key,
            plan.generation,
            codec.encode(list(plan.scope)),
        ),
    )


def _latest(
    db: sqlite3.Connection, evidence: AttachmentEvidence, volume: Volume
) -> RebindPlan | None:
    row = db.execute(
        """SELECT p.key,p.id FROM rebind_activation a JOIN rebind_plan p ON p.id=a.plan
           WHERE a.space=? ORDER BY a.generation DESC LIMIT 1""",
        (evidence.claim.workspace.raw,),
    ).fetchone()
    if row is None:
        return None
    plan = _lookup(db, evidence, row[0], volume)
    if plan is None or plan.identity.raw != row[1]:
        raise StoreError("InvalidStore", "rebind activation lost its plan")
    return plan


def _enroll_adoption(
    evidence: AttachmentEvidence, scope: Scope, volume: Volume, db: sqlite3.Connection
) -> None:
    claim = evidence.claim
    seal = evidence.seal
    assert seal is not None and claim.adoption_volume == volume
    db.execute(
        "INSERT INTO rebind_enrollment VALUES(?,?,?,?)",
        (claim.workspace.raw, seal.identity.raw, *volume),
    )
    if scope == seal.root.scope:
        return
    key = b"yeokcham/adoption-rebind/v1\0" + claim.identity.raw
    plan = _plan(evidence, key, 1, scope, volume)
    _record_plan(db, claim.workspace, key, plan)
    db.execute(
        "INSERT INTO rebind_activation VALUES(?,?,?)",
        (claim.workspace.raw, 1, plan.identity.raw),
    )


class ManagedRebindReader(ManagedCaptureReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _ReaderMetadata.open(path, repository, timeout=timeout, read_only=True)
        )

    def inspect_rebind(self, space: WorkspaceId) -> RebindStatus:
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            evidence = _active(metadata, db, space)
            volume = _volume(db, evidence)
            active = None if volume is None else _latest(db, evidence, volume)
        binding = evidence if active is None else _project(evidence, active.scope)
        assert binding.seal is not None
        return RebindStatus(
            volume is not None,
            active,
            native.inspect(
                binding.claim, binding.seal, metadata._protected_directories()
            ),
        )

    def inspect_capture_attachment(
        self, space: WorkspaceId
    ) -> AttachmentEvidence | None:
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            return _capture_binding(db, metadata._claim_evidence(db, space))


class ManagedRebindStore(ManagedCaptureStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_WriterMetadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_WriterMetadata.open(path, repository, timeout=timeout))

    def enroll_rebind(self, space: WorkspaceId) -> AttachmentSealId:
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection() as db:
                evidence = _active(metadata, db, space)
                existing = _volume(db, evidence)
                if existing is None:
                    metadata._require_unowned(db, space)
            assert evidence.seal is not None
            if existing is not None:
                self._seal_replay()
                return evidence.seal.identity
            scope, volume = self._placement(evidence)
            # Earlier adoptions pinned this volume in the claim before creating Save 0.
            pinned = evidence.claim.adoption_volume
            if pinned is not None and pinned != volume:
                raise StoreError("RecoveryRequired", "original adoption volume changed")
            if scope != evidence.seal.root.scope and pinned is None:
                raise StoreError(
                    "RecoveryRequired", "enrollment needs the original native binding"
                )
            with metadata._transaction("rebind-enrollment") as db:
                db.execute(
                    "INSERT INTO rebind_enrollment VALUES(?,?,?,?)",
                    (space.raw, evidence.seal.identity.raw, *volume),
                )
            return evidence.seal.identity

    def _placement(self, evidence: AttachmentEvidence) -> tuple[Scope, Volume]:
        protected = self._metadata._protected_directories()
        original = _sample(evidence, protected)
        if _sample(evidence, protected) != original:
            raise StoreError("RecoveryRequired", "rebind placement changed")
        return original

    def _read_rebind(
        self, db: sqlite3.Connection, space: WorkspaceId, key: bytes
    ) -> tuple[AttachmentEvidence, Volume, RebindPlan | None, RebindPlan | None]:
        evidence = _active(self._metadata, db, space)
        volume = _volume(db, evidence)
        if volume is None:
            message = "Space has no original rebind enrollment"
            if evidence.claim.adoption_volume is not None:
                message += "; run rebind-enroll to verify the pinned adoption volume"
            raise StoreError("RecoveryRequired", message)
        return (
            evidence,
            volume,
            _lookup(db, evidence, key, volume),
            _latest(db, evidence, volume),
        )

    def plan_rebind(self, space: WorkspaceId, key: bytes) -> RebindPlan:
        _key(key)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection() as db:
                evidence, volume, prior, current = self._read_rebind(db, space, key)
                if prior is None:
                    metadata._require_unowned(db, space)
            if prior is not None:
                self._seal_replay()
                return prior
            scope, actual = self._placement(evidence)
            assert evidence.seal is not None
            previous = evidence.seal.root.scope if current is None else current.scope
            if actual != volume or scope == previous:
                raise StoreError(
                    "RecoveryRequired",
                    "rebind needs a distinct scope on the enrolled volume",
                )
            plan = _plan(
                evidence,
                key,
                1 if current is None else current.generation + 1,
                scope,
                volume,
            )
            with metadata._transaction("rebind-plan") as db:
                _record_plan(db, space, key, plan)
            return plan

    def confirm_rebind(
        self, space: WorkspaceId, key: bytes, confirm: RebindPlanId
    ) -> RebindPlan:
        _key(key)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection() as db:
                evidence, volume, plan, current = self._read_rebind(db, space, key)
                if plan is None or plan.identity != confirm:
                    raise StoreError("RequestMismatch", "exact rebind preview required")
                replay = (
                    db.execute(
                        "SELECT 1 FROM rebind_activation WHERE plan=?", (confirm.raw,)
                    ).fetchone()
                    is not None
                )
                if not replay:
                    metadata._require_unowned(db, space)
            if replay:
                self._seal_replay()
                return plan
            if plan.generation != (
                1 if current is None else current.generation + 1
            ) or self._placement(evidence) != (plan.scope, volume):
                raise StoreError("Stale", "rebind successor placement changed")
            with metadata._transaction("rebind-activation") as db:
                db.execute(
                    "INSERT INTO rebind_activation VALUES(?,?,?)",
                    (space.raw, plan.generation, plan.identity.raw),
                )
            return plan

    def _capture_attachment(
        self, db: sqlite3.Connection, space: WorkspaceId
    ) -> AttachmentEvidence | None:
        return _capture_binding(db, super()._capture_attachment(db, space))

    def _refresh_managed_attachment(
        self, attachment: AttachmentEvidence | None
    ) -> AttachmentEvidence | None:
        if attachment is None or attachment.seal is None:
            return attachment
        with _native_errors():
            boot = native.boot_id()
        if attachment.seal.root.boot == boot:
            return attachment

        # Reconciliation holds the workspace lock and has checked for a restore owner.
        metadata = self._metadata
        space = attachment.claim.workspace
        key = _BOOT_KEY + boot
        with _capture_inputs(metadata) as db:
            evidence, volume, prior, current = self._read_rebind(db, space, key)
        scope, actual = self._placement(evidence)
        if scope[0] != boot or actual != volume:
            raise StoreError("RecoveryRequired", "reboot needs the enrolled volume")
        generation = 1 if current is None else current.generation + 1
        plan = _plan(evidence, key, generation, scope, volume)
        if prior is not None and prior != plan:
            raise StoreError("RecoveryRequired", "reboot rebind preview changed")
        with metadata._transaction("rebind-activation") as db:
            if prior is None:
                _record_plan(db, space, key, plan)
            db.execute(
                "INSERT INTO rebind_activation VALUES(?,?,?)",
                (space.raw, generation, plan.identity.raw),
            )
        return _project(evidence, scope)


def _capture_binding(
    db: sqlite3.Connection,
    evidence: AttachmentEvidence | None,
) -> AttachmentEvidence | None:
    if evidence is None or evidence.seal is None:
        return evidence
    volume = _volume(db, evidence)
    active = None if volume is None else _latest(db, evidence, volume)
    return evidence if active is None else _project(evidence, active.scope)


def _restore_binding(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    space: WorkspaceId,
    intent: bytes,
    rebind: bytes | None,
) -> AttachmentEvidence | None:
    row = db.execute(
        "SELECT rebind FROM restore_rebind WHERE intent=?", (intent,)
    ).fetchone()
    if row != (None if rebind is None else (rebind,)):
        raise StoreError("InvalidStore", "restore intent rebind projection changed")
    if rebind is None:
        return metadata._claim_evidence(db, space)
    evidence = _active(metadata, db, space)
    volume = _volume(db, evidence)
    key = db.execute(
        """SELECT p.key FROM rebind_activation a JOIN rebind_plan p ON p.id=a.plan
           WHERE a.space=? AND a.plan=?""",
        (space.raw, rebind),
    ).fetchone()
    if volume is None or key is None:
        raise StoreError("InvalidStore", "stored restore rebind is unavailable")
    plan = _lookup(db, evidence, key[0], volume)
    if plan is None or plan.identity.raw != rebind:
        raise StoreError("InvalidStore", "stored restore rebind identity changed")
    return _project(evidence, plan.scope)


class _ReboundReaderMetadata(_ReaderMetadata):
    _compact_restore_observation = True
    _fixed_restore_ignore = True
    _restore_observation_limits = obs.MEDIUM_LIMITS
    _capture_export_limits = obs.MEDIUM_LIMITS
    profile = rebound_restore_schema.PROFILE
    _marker_prefix = rebound_restore_schema.MARKER
    _expected_schema = staticmethod(rebound_restore_schema.expected_schema)

    def _restore_attachment(
        self,
        db: sqlite3.Connection,
        space: WorkspaceId,
        intent: bytes,
        rebind: bytes | None,
    ) -> AttachmentEvidence | None:
        return _restore_binding(self, db, space, intent, rebind)


class _ReboundWriterMetadata(_WriterMetadata):
    _compact_restore_observation = True
    _fixed_restore_ignore = True
    _restore_observation_limits = obs.MEDIUM_LIMITS
    _capture_export_limits = obs.MEDIUM_LIMITS
    profile = rebound_restore_schema.PROFILE
    _marker_prefix = rebound_restore_schema.MARKER
    _expected_schema = staticmethod(rebound_restore_schema.expected_schema)
    _install_schema = staticmethod(rebound_restore_schema.install)

    def _restore_attachment(
        self,
        db: sqlite3.Connection,
        space: WorkspaceId,
        intent: bytes,
        rebind: bytes | None,
    ) -> AttachmentEvidence | None:
        return _restore_binding(self, db, space, intent, rebind)

    def _restore_intent_attachment(
        self, db: sqlite3.Connection, space: WorkspaceId
    ) -> tuple[AttachmentEvidence | None, bytes | None]:
        evidence = self._claim_evidence(db, space)
        if evidence is None:
            return None, None
        volume = _volume(db, evidence)
        active = None if volume is None else _latest(db, evidence, volume)
        if active is None:
            return evidence, None
        return _project(evidence, active.scope), active.identity.raw

    def _record_restore_binding(
        self,
        db: sqlite3.Connection,
        space: WorkspaceId,
        intent: bytes,
        rebind: bytes | None,
    ) -> None:
        if rebind is not None:
            db.execute("INSERT INTO restore_rebind VALUES(?,?)", (intent, rebind))

    def _require_in_place_binding(
        self, db: sqlite3.Connection, space: WorkspaceId, rebind: bytes | None
    ) -> None:
        _, current = self._restore_intent_attachment(db, space)
        if current != rebind:
            raise StoreError(
                "Stale", "restore plan uses an obsolete attachment generation"
            )


class ReboundRestoreReader(ManagedRebindReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _ReboundReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )


class ReboundRestoreStore(ManagedRebindStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_ReboundWriterMetadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_ReboundWriterMetadata.open(path, repository, timeout=timeout))

    def _cancellation_projection(
        self, context: _Application
    ) -> tuple[StageInputs, NativeKey] | None:
        expected = context.inputs.binding.keys[-1]
        if native.boot_id() == expected.boot:
            return None
        metadata = self._metadata
        if context.started is not None:
            raise StoreError(
                "RecoveryRequired", "confirmed restore needs exact Recovery"
            )
        return _stable_restore_projection(metadata, context)


def _stable_restore_projection(
    metadata: _AttachmentMetadata,
    context: _Application,
    *,
    stage_names: tuple[bytes, ...] = (b"0",),
) -> tuple[StageInputs, NativeKey]:
    with metadata._connection() as db:
        evidence = _active(metadata, db, context.operation.plan.intent.workspace)
        enrolled = _volume(db, evidence)
    if enrolled is None:
        raise StoreError(
            "RecoveryRequired", "cross-boot restore needs stable enrollment"
        )
    protected = metadata._protected_directories()
    scope, volume = _sample(evidence, protected)
    if volume != enrolled or _sample(evidence, protected) != (scope, volume):
        raise StoreError("RecoveryRequired", "cross-boot restore placement changed")
    inputs = replace(
        context.inputs, attachment=_project(context.inputs.attachment, scope)
    )
    staged = context.prepared.staged
    generation = _project_key(staged.stage, scope)
    private = _private_stage(metadata, inputs)
    with _native_errors(), private._owner() as owner:
        matches = [name for name in stage_names if native._present(owner, name)]
        if len(matches) != 1:
            raise StoreError(
                "RecoveryRequired", "cross-boot private stage placement changed"
            )
        with private._generation(owner, matches[0], generation) as stage:
            if native.stable_volume(metadata._files.root, owner, stage) != enrolled:
                raise StoreError(
                    "RecoveryRequired", "cross-boot private stage volume changed"
                )
    return inputs, generation


def managed_store_types(
    profile: str,
) -> tuple[type[ManagedCaptureStore], type[ManagedCaptureReader]]:
    if profile == "managed":
        return ManagedCaptureStore, ManagedCaptureReader
    if profile == "managed-rebind":
        return ManagedRebindStore, ManagedRebindReader
    if profile == "managed-rebind-restore":
        return ReboundRestoreStore, ReboundRestoreReader
    if profile == "reference-workflow":
        from .reference_workflow_store import (
            ReferenceWorkflowReader,
            ReferenceWorkflowStore,
        )

        return ReferenceWorkflowStore, ReferenceWorkflowReader
    if profile == "reviewed-workflow":
        from .review_workflow_store import ReviewWorkflowReader, ReviewWorkflowStore

        return ReviewWorkflowStore, ReviewWorkflowReader
    if profile == "governed-workflow":
        from .governed_workflow_store import (
            GovernedWorkflowReader,
            GovernedWorkflowStore,
        )

        return GovernedWorkflowStore, GovernedWorkflowReader
    raise ValueError("a managed profile is required")
