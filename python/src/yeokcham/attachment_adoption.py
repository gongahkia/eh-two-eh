"""Adopt an existing directory by publishing only its sealed marker."""

import os
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from functools import partial
from pathlib import Path

from . import _attachment_linux as native
from . import _observation_linux as linux
from . import observation as obs
from .attachment_control import (
    AttachmentBinding,
    AttachmentSeal,
    AttachmentToken,
    NativeKey,
)
from .attachment_reader import AttachmentEvidence, RecordedPhase
from .attachment_writer import (
    _RENAME_NOREPLACE,
    AttachmentReceipt,
    AttachmentWriter,
    _capture_parent,
    _native_errors,
    _parents,
    _placement_lock,
    _require_absent,
    _store_overlap,
    _WritableMetadata,
    _write_marker,
)
from .detached_store import SpaceState
from .errors import Code, ContentError
from .identities import WorkspaceId
from .managed_rebind import (
    _capture_binding,
    _enroll_adoption,
    _project,
    _project_key,
)
from .object_files import StoreError


def _exclude_nested(root: int, metadata: _WritableMetadata, *, marked: bool) -> None:
    limits = metadata._capture_export_limits
    protected = metadata._protected_directories()
    device = os.fstat(root).st_dev
    entries = 0

    def walk(fd: int, depth: int) -> None:
        nonlocal entries
        if os.fstat(fd).st_dev != device or linux.casefold(fd):
            raise StoreError("RecoveryRequired", "adoption crosses a native boundary")
        if depth or not marked:
            obs._check_ancestor(fd, protected)
        elif any(
            native._present(fd, name) for name in obs._RESERVED - {native._META}
        ) or all(native._present(fd, name) for name in obs._STORE_MARKERS):
            raise StoreError(
                "RecoveryRequired",
                "foreign repository metadata beside the adoption marker",
            )
        # Visit ignored directories as well. A Save's ignore rules cannot hide an owner.
        with os.scandir(fd) as children:
            for child in children:
                if not depth and marked and os.fsencode(child.name) == native._META:
                    continue
                entries += 1
                if entries > limits.entries:
                    raise ContentError(
                        Code.RESOURCE_LIMIT, "adoption ownership inventory"
                    )
                if child.is_dir(follow_symlinks=False):
                    if depth >= limits.depth:
                        raise ContentError(
                            Code.RESOURCE_LIMIT, "adoption directory depth"
                        )
                    with obs._fd(
                        linux.open_at(fd, os.fsencode(child.name), linux.DIRECTORY)
                    ) as directory:
                        walk(directory, depth + 1)

    walk(root, 0)


@contextmanager
def _survey(
    metadata: _WritableMetadata,
    parent: AttachmentBinding,
    leaf: bytes,
    root_key: NativeKey,
    seal: AttachmentSeal | None = None,
) -> Iterator[obs.ObservedDirectory]:
    protected = metadata._protected_directories()
    boot = native.boot_id()

    @contextmanager
    def bind() -> Iterator[tuple[int, ...]]:
        with (
            native._anchor_chain(parent, boot, protected) as chain,
            obs._fd(linux.open_at(chain[-1], leaf, linux.DIRECTORY)) as root,
        ):
            native._adoptable_directory(root)
            if native._key(root, boot) != root_key:
                raise StoreError(
                    "RecoveryRequired", "adoption directory identity changed"
                )
            marker = (
                nullcontext()
                if seal is None
                else native._marker_evidence(root, boot, seal, adopted=True)
            )
            with marker:
                _exclude_nested(root, metadata, marked=seal is not None)
                yield *chain, root

    with obs._observe_bound(
        b"existing attachment",
        bind,
        metadata._capture_export_limits,
        protected,
        root_metadata=None if seal is None else native._META,
        use_ignore_rules=True,
    ) as result:
        if isinstance(result, obs.ObservationRefused):
            raise StoreError(
                "RecoveryRequired",
                f"cannot capture the existing directory: {result.detail}",
            )
        yield result


def _pending_binding(
    metadata: _WritableMetadata, evidence: AttachmentEvidence
) -> AttachmentEvidence:
    claim = evidence.claim
    volume = claim.adoption_volume
    assert volume is not None
    boot = native.boot_id()
    protected = metadata._protected_directories()
    with (
        obs._binding(claim.parent.components, protected) as parent,
        obs._binding(claim.staging.components, protected) as stage,
        obs._fd(linux.open_at(parent[-1], claim.leaf, linux.DIRECTORY)) as root,
    ):
        if native.stable_volume(*parent[1:], *stage[1:], root) != volume:
            raise StoreError("RecoveryRequired", "pending adoption volume changed")
        projected = _project(evidence, native._key(parent[-1], boot).scope)
        if projected.seal is not None and native.inspect(
            projected.claim, projected.seal, protected
        ) not in (native.Placement.DESTINATION, native.Placement.STAGING):
            raise StoreError("RecoveryRequired", "pending adoption placement changed")
        return projected


def adopt(
    writer: AttachmentWriter,
    space: WorkspaceId,
    parent: Path,
    staging: Path,
    leaf: bytes,
    key: bytes,
    token: AttachmentToken,
) -> AttachmentReceipt:
    metadata = writer._metadata
    if not metadata._peer_history:
        raise ContentError(
            Code.UNSUPPORTED,
            "existing-directory adoption needs a peer workflow profile",
        )
    with metadata._writer(space), _native_errors():
        parent_parts = obs._components(os.fsencode(parent))
        staging_parts = obs._components(os.fsencode(staging))
        obs._components(os.fsencode(parent) + b"/" + leaf)
        with metadata._connection(read_only=False) as db:
            evidence = metadata._claim_evidence(db, space)
            if evidence is None and (
                metadata._state(db, space) != SpaceState(space, 0, None, 0)
                or db.execute(
                    """SELECT 1 FROM save_request WHERE space=?
                       UNION ALL SELECT 1 FROM workflow_checkout WHERE space=? LIMIT 1""",
                    (space.raw, space.raw),
                ).fetchone()
                is not None
            ):
                raise StoreError("RequestMismatch", "adoption requires a fresh Space")
        if evidence is None:
            boot = native.boot_id()
            protected = metadata._protected_directories()
            target = _capture_parent(parent_parts, boot, protected)
            staged = _capture_parent(staging_parts, boot, protected)
            _store_overlap(metadata.path, target, staged)
            if (
                target.keys[0] != staged.keys[0]
                or target.keys[-1] in staged.keys
                or staged.keys[-1] in target.keys
            ):
                raise StoreError("RecoveryRequired", "overlapping adoption parents")
            with (
                native._anchor_chain(target, boot, protected) as bound,
                obs._fd(linux.open_at(bound[-1], leaf, linux.DIRECTORY)) as root,
                native._anchor_chain(staged, boot, protected) as stage,
            ):
                native._adoptable_directory(root)
                obs._check_ancestor(root, protected)
                root_key = native._key(root, boot)
                if root_key.scope != target.keys[0].scope:
                    raise StoreError(
                        "RecoveryRequired", "adoption root crosses a native boundary"
                    )
                _require_absent(stage[-1], token.hex().encode("ascii"))
                try:
                    volume = native.stable_volume(*bound[1:], *stage[1:], root)
                except native._Mismatch:
                    # Older qualified layouts can still adopt in the original scope.
                    volume = None
            with _survey(metadata, target, leaf, root_key) as observed:
                metadata._publish(
                    observed.snapshot, observed.resolve, reuse_existing=True
                )
                evidence = metadata.claim(
                    space,
                    key,
                    token,
                    target,
                    staged,
                    leaf,
                    observed.snapshot,
                    adopted=root_key,
                    adoption_volume=volume,
                )
        claim = evidence.claim
        if claim.adopted is None or (
            claim.parent.components,
            claim.staging.components,
            claim.leaf,
        ) != (parent_parts, staging_parts, leaf):
            raise StoreError("RequestMismatch", "original adoption placement required")
        return writer._resume(evidence, key, token)


def resume_adoption(
    metadata: _WritableMetadata, evidence: AttachmentEvidence
) -> AttachmentReceipt:
    active = evidence.phase is RecordedPhase.ACTIVATION
    volume = evidence.claim.adoption_volume
    if active:
        with metadata._connection(read_only=False) as db:
            binding = _capture_binding(db, evidence)
        assert binding is not None
    elif volume is not None:
        binding = _pending_binding(metadata, evidence)
    else:
        binding = evidence
    claim = binding.claim
    root_key = claim.adopted
    assert root_key is not None
    protected = metadata._protected_directories()
    _store_overlap(metadata.path, claim.parent, claim.staging)
    stage_name = claim.token.hex().encode("ascii")
    seal = binding.seal
    with (
        _placement_lock(),
        _parents(claim, protected) as (parent, stage, boot),
        obs._fd(linux.open_at(parent, claim.leaf, linux.DIRECTORY)) as root,
    ):
        native._adoptable_directory(root)
        if native._key(root, boot) != root_key:
            raise StoreError("RecoveryRequired", "adoption directory identity changed")
        marked = native._present(root, native._META)
        if not active:
            with _survey(
                metadata, claim.parent, claim.leaf, root_key, seal if marked else None
            ) as observed:
                if observed.snapshot != claim.initial_state:
                    raise StoreError(
                        "RecoveryRequired",
                        "existing directory changed since its adoption claim",
                    )
            if seal is None:
                _require_absent(stage, stage_name)
                _require_absent(root, native._META)
                original = evidence.claim
                original_root = original.adopted
                assert original_root is not None
                os.mkdir(stage_name, 0o700, dir_fd=stage)
                with obs._fd(
                    linux.open_at(stage, stage_name, linux.DIRECTORY)
                ) as stage_marker:
                    recorded = _write_marker(
                        original,
                        boot,
                        original_root,
                        stage_marker,
                        project_key=partial(_project_key, scope=original_root.scope),
                    )
                os.fsync(stage)
                evidence = metadata.record_seal(evidence, recorded)
                binding = _project(evidence, root_key.scope)
                seal = binding.seal
                assert seal is not None
            if not marked:
                with (
                    obs._fd(
                        linux.open_at(stage, stage_name, linux.DIRECTORY)
                    ) as stage_marker,
                    native._sealed_marker(stage_marker, boot, seal),
                ):
                    linux._checked(
                        linux._LIBC.renameat2(
                            stage, stage_name, root, native._META, _RENAME_NOREPLACE
                        )
                    )
                metadata._event("attachment-adoption-published")
        assert seal is not None
        _require_absent(stage, stage_name)
        with native._marker_evidence(root, boot, seal, adopted=True) as (
            marker,
            locator,
        ):
            for fd in (marker, locator, root, parent, stage):
                os.fsync(fd)

    # The installed marker also fences pending adoptions. Complete the Save
    # and recheck its working files while other projects can place markers.
    if not active:
        metadata._append_capture_locked(
            claim.workspace,
            claim.initial_state,
            metadata._files.read,
            expected=SpaceState(claim.workspace, 0, None, 0),
            key=b"yeokcham/reference/adopt/v1\0" + claim.identity.raw,
            reuse_existing=True,
        )
        with _survey(metadata, claim.parent, claim.leaf, root_key, seal) as observed:
            if observed.snapshot != claim.initial_state:
                raise StoreError(
                    "RecoveryRequired", "installed adoption State differs from Save 0"
                )
    if native.inspect(claim, seal, protected) is not native.Placement.DESTINATION:
        raise StoreError("RecoveryRequired", "adoption placement could not be verified")
    rebind = None
    if not active and volume is not None:
        if _pending_binding(metadata, evidence) != binding:
            raise StoreError("RecoveryRequired", "pending adoption binding changed")
        rebind = partial(_enroll_adoption, evidence, seal.root.scope, volume)
    receipt = metadata.activate(evidence, on_activation=rebind)
    if rebind is not None:
        with metadata._connection() as db:
            installed = _capture_binding(
                db, metadata._claim_evidence(db, claim.workspace)
            )
        if installed is None or (installed.claim, installed.seal) != (claim, seal):
            raise StoreError(
                "RecoveryRequired", "adoption rebind could not be confirmed"
            )
    if native.inspect(claim, seal, protected) is not native.Placement.DESTINATION:
        raise StoreError(
            "RecoveryRequired", "adoption placement changed during activation"
        )
    return receipt
