"""Explicit archive-backed retirement of an ordinary completed restore stage."""

import os
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from . import _attachment_linux as native
from . import _observation_linux as linux
from . import archive_lifecycle, codec
from . import observation as obs
from .archive_coverage import ArchiveBase, CiphertextId, _verified_objects
from .archive_image import archive_image
from .archive_receipt import ArchiveCompletion
from .archive_workflow_store import ArchiveWorkflowStore, _load
from .attachment_control import NativeKey
from .attachment_writer import _RENAME_NOREPLACE, _native_errors
from .errors import Code, require
from .identities import SnapshotId, StoredObjectId, WorkspaceId
from .managed_rebind import _stable_restore_projection
from .object_files import StoreError
from .private_store import _key
from .restore_apply_native import _original_keys
from .restore_applying_store import _Application, _required
from .restore_committed_store import _read_committed
from .restore_completed_store import _read_completed
from .restore_materialized_native import _members
from .restore_materialized_store import _actions, _read_materialized
from .restore_operation_progress import OperationAction, RestoreOperationId
from .restore_prepared_store import _private_stage
from .restore_stage import PrivateStage, StageState, load_state
from .signing_provider import verify_ed25519


@dataclass(frozen=True)
class StageRetirement:
    operation: RestoreOperationId
    retained: SnapshotId
    working: SnapshotId
    archive: CiphertextId
    status: Literal["Quarantined", "Purged"]


def _read_backup(
    store: ArchiveWorkflowStore,
    key: bytes,
    epoch_key: bytes,
    manifest: bytes,
    read: Callable[[CiphertextId], bytes | None],
    base: ArchiveBase | None,
) -> tuple[CiphertextId, Mapping[StoredObjectId, bytes], bytes]:
    metadata = store._metadata
    with metadata._reader(), metadata._connection() as db:
        prior = _load(db, metadata.repository, key)
        require(prior is not None, Code.UNAVAILABLE, "archive request is missing")
        assert prior is not None
        archive_lifecycle.require_active(db, prior.generation)
        receipt = db.execute(
            """SELECT u.manifest,r.signature,r.objects FROM archive_upload u
               JOIN archive_receipt r USING(generation) WHERE u.generation=?""",
            (prior.generation,),
        ).fetchone()
    require(receipt is not None, Code.UNAVAILABLE, "archive has no completed receipt")
    assert receipt is not None
    identity = CiphertextId(receipt[0])
    completed = ArchiveCompletion(prior.scope, prior.generation, identity)
    verify_ed25519(prior.receipt_key, completed.signing_bytes(), receipt[1])
    coverage, objects, image = _verified_objects(
        scope=prior.scope,
        key=epoch_key,
        expected=prior.history,
        acknowledged_manifest=identity,
        encrypted_manifest=manifest,
        read=read,
        base=base,
    )
    require(
        coverage.objects == receipt[2],
        Code.INTEGRITY,
        "archive receipt coverage differs",
    )
    return identity, objects, image


def _original_inventory(
    context: _Application, scope: tuple[bytes, bytes, int, int]
) -> dict[obs.RawPath, NativeKey]:
    slots = {
        action.path: action.slot
        for action in _actions(context)
        if action.before is not None
    }
    keys = {}
    for path, key in _original_keys(context.prepared.staged.observation).items():
        for length in range(1, len(path) + 1):
            slot = slots.get(path[:length])
            if slot is not None:
                keys[(slot, *path[length:])] = key.in_scope(scope)
                break
    return keys


def _survey_retirement(
    private: PrivateStage,
    name: bytes,
    generation: NativeKey,
    expected: StageState,
    keys: dict[obs.RawPath, NativeKey],
    *,
    partial: bool,
) -> obs.ObservationEvidence:
    with private.observe(name, generation, copy_ignore_bytes=True) as observed:
        actual = load_state(observed.snapshot, observed.resolve)
        if not partial and actual.entries != expected.entries:
            raise StoreError(
                "RecoveryRequired", "retained stage differs from the archived State"
            )
        for entry in observed.evidence.entries:
            wanted = expected.entries.get(entry.path)
            found = actual.entries[entry.path]
            if (
                wanted is None
                or entry.key != keys.get(entry.path)
                or found.mode != wanted.mode
                or (
                    found.mode != 3
                    and (found.reference != wanted.reference or entry.stamp.links != 1)
                )
            ):
                raise StoreError("RecoveryRequired", "retained stage member changed")
        with (
            private._owner() as parent,
            private._generation(parent, name, generation) as folder,
        ):
            _members(folder, {entry.path[0] for entry in observed.evidence.entries})
        return observed.evidence


def _empty_stage(
    store: ArchiveWorkflowStore,
    private: PrivateStage,
    fd: int,
    evidence: obs.ObservationEvidence,
) -> None:
    children: dict[obs.RawPath, list[obs.ObservedEntry]] = {}
    for entry in evidence.entries:
        children.setdefault(entry.path[:-1], []).append(entry)

    def clear(parent: int, path: obs.RawPath, stamp: obs.NativeStamp) -> None:
        members = children.get(path, [])
        obs._same(obs._stamp(os.fstat(parent)), stamp, path)
        _members(parent, {member.path[-1] for member in members})
        for member in members:
            name = member.path[-1]
            is_directory = stat.S_ISDIR(member.stamp.mode)
            if is_directory:
                with obs._fd(linux.open_at(parent, name, linux.DIRECTORY)) as child:
                    clear(child, member.path, member.stamp)
            with obs._fd(linux.open_at(parent, name, linux.PIN)) as pin:
                if private._key(pin) != member.key:
                    raise StoreError("RecoveryRequired", "retained stage name changed")
                if is_directory:
                    os.rmdir(name, dir_fd=parent)
                else:
                    obs._same(obs._stamp(os.fstat(pin)), member.stamp, member.path)
                    os.unlink(name, dir_fd=parent)
                os.fsync(parent)
                store._metadata._event("restore-stage-member-purged")
        _members(parent, set())
        os.fsync(parent)

    clear(fd, (), evidence.root)


def retire_restore_stage(
    store: ArchiveWorkflowStore,
    space: WorkspaceId,
    *,
    key: bytes,
    archive_key: bytes,
    epoch_key: bytes,
    encrypted_manifest: bytes,
    read: Callable[[CiphertextId], bytes | None],
    base: ArchiveBase | None = None,
    purge: bool = False,
    quiesced: bool = False,
    quarantine_first: bool = False,
) -> StageRetirement:
    """Quarantine an archived stage or explicitly purge it after writers stop."""
    _key(key)
    _key(archive_key)
    if type(purge) is not bool or (purge and quiesced is not True):
        raise ValueError("native stage purge requires explicit workspace quiescence")
    archive, objects, image = _read_backup(
        store, archive_key, epoch_key, encrypted_manifest, read, base
    )
    quarantine = b"retired-" + archive.hex().encode("ascii")
    purging = b"purging-" + archive.hex().encode("ascii")
    names = (b"0", quarantine, purging)
    metadata = store._metadata
    with metadata._writer(space):
        with metadata._connection(read_only=False) as db:
            (archive_generation,) = db.execute(
                "SELECT generation FROM archive_request WHERE key=?", (archive_key,)
            ).fetchone()
            archive_lifecycle.require_active(db, archive_generation)
            metadata._require_unowned(db, space)
            context = _required(metadata, db, space, key)
            if context.operation.progress.action is not OperationAction.COMPLETE:
                raise StoreError(
                    "Stale", "stage retirement requires an ordinary Done restore"
                )
            proof = _read_materialized(db, context)
            switched = _read_committed(metadata, db, context, proof)
            done = _read_completed(db, context, proof, switched)
            assert (
                done is not None and done.receipt is not None and switched is not None
            )
        receipt = done.receipt
        operation = done.operation.identity
        with archive_image(image, metadata.repository) as (db, _):
            row = db.execute(
                """SELECT serial,committed_serial,generation,retained
                   FROM restore_completed WHERE operation=?""",
                (operation.raw,),
            ).fetchone()
        require(
            row is not None
            and row
            == (
                done.operation.progress.serial,
                switched.operation.progress.serial,
                codec.encode(receipt.generation.value()),
                receipt.retained_state.raw,
            ),
            Code.INTEGRITY,
            "archive lacks the exact Done stage",
        )
        expected = load_state(receipt.retained_state, objects.get)
        metadata._verify(receipt.retained_state)
        inputs, generation = context.inputs, receipt.generation
        if generation.boot != native.boot_id():
            inputs, generation = _stable_restore_projection(
                metadata, context, stage_names=names
            )
        private = _private_stage(metadata, inputs)
        keys = _original_inventory(context, generation.scope)
        require(
            expected.entries.keys() == keys.keys(),
            Code.INTEGRITY,
            "archived stage inventory differs",
        )
        with _native_errors(), private._owner() as parent:
            matches = [name for name in names if native._present(parent, name)]
            if len(matches) != 1 or native._present(
                parent, private.candidate(context.prepared.staged.nonce)
            ):
                raise StoreError(
                    "RecoveryRequired", "ambiguous or missing retirement stage"
                )
            leaf = matches[0]
            if purge and leaf == b"0" and not quarantine_first:
                raise StoreError("Stale", "purge requires a quarantined stage")
            if not purge and leaf == purging:
                raise StoreError("Stale", "stage already has a purge intent")
            _survey_retirement(
                private, leaf, generation, expected, keys, partial=leaf == purging
            )
            destination = purging if purge else quarantine
            steps = (
                (quarantine, destination) if purge and leaf == b"0" else (destination,)
            )
            partial = leaf == purging
            for successor in steps:
                if leaf != successor:
                    with private._generation(parent, leaf, generation):
                        linux._checked(
                            linux._LIBC.renameat2(
                                parent,
                                leaf,
                                parent,
                                successor,
                                _RENAME_NOREPLACE,
                            )
                        )
                # A retry may see the new name before its parent was synced.
                os.fsync(parent)
                if leaf != successor:
                    metadata._event(
                        "restore-stage-purge-authorized"
                        if successor == purging
                        else "restore-stage-quarantined"
                    )
                evidence = _survey_retirement(
                    private, successor, generation, expected, keys, partial=partial
                )
                if successor == purging:
                    with private._generation(parent, successor, generation) as stage:
                        _empty_stage(store, private, stage, evidence)
                leaf = successor
            os.fsync(parent)
        return StageRetirement(
            operation,
            receipt.retained_state,
            context.inputs.checkpoint.working,
            archive,
            "Purged" if purge else "Quarantined",
        )
