"""Back up, recover and retire workspace data through the archive protocol."""

import argparse
import errno
import hashlib
import os
import sys
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TypedDict

from . import archive_lifecycle, archive_limits, archive_range, cli_context, codec
from .archive_artifact import ArchiveArtifact, open_archive, write_archive
from .archive_coverage import (
    ArchiveBase,
    ArchiveCatalog,
    ArchivedSave,
    ArchiveHistory,
    CiphertextId,
    _read_manifest,
    read_archive_metadata,
    require_archive_base,
    walk_segmented_objects,
)
from .archive_crypto import AccountId, ArchiveBlobKind, ArchiveEpochId, ArchiveScope
from .archive_image import archive_image
from .archive_install import (
    ArchivedLayout,
    ArchivedPeerHistory,
    archived_shared_record,
    inspect_archive_layout,
    install_archive_history,
)
from .archive_receipt import (
    ArchiveCompletion,
    recover_archived_restore,
    recover_archived_save,
)
from .archive_recovery_key import (
    load_recovery_key,
    provision_recovery_key,
    recover_epoch_key,
)
from .archive_workflow_store import saved_range
from .authority_bundle import EpochId
from .detached_store import SpaceState
from .errors import Code, ContentError, require
from .governed_workflow_store import GovernedWorkflowReader, GovernedWorkflowStore
from .identities import (
    CaptureId,
    RecordId,
    RepositoryId,
    SnapshotId,
    WorkspaceId,
)
from .object_files import StoreError, check_runtime_build, checked_path
from .observation import _fd
from .private_store import _key
from .reference_incremental_io import _DIR, open_incremental
from .reference_workflow_cli import _public_key, trust_arguments
from .restore_operation_progress import RestoreOperationId
from .restore_stage_retirement import retire_restore_stage
from .retained_roots import retained_roots
from .save_reference import SaveReference
from .signing_provider import verify_ed25519
from .snapshot_packet import SnapshotPacket
from .ssh_agent_signer import ssh_agent_signer


class _RecoveryInputs(TypedDict):
    expected_completion: ArchiveCompletion
    trusted_receipt_key: bytes
    signature: bytes
    recovery_key: bytes
    wrapped_key: bytes
    expected: ArchiveHistory
    encrypted_manifest: bytes
    read: Callable[[CiphertextId], bytes | None]
    base: ArchiveBase | None


@dataclass(frozen=True)
class _Readback:
    recovery_key: bytes
    epoch_key: bytes
    catalog: ArchiveCatalog

    @property
    def history(self) -> ArchiveHistory:
        return self.catalog.history


def configure(parser: argparse.ArgumentParser) -> None:
    operations = parser.add_subparsers(
        dest="backup_mode", required=True, metavar="MODE"
    )
    create = operations.add_parser(
        "create", help="write and verify an encrypted archive"
    )
    recover = operations.add_parser(
        "recover", help="install verified private history on this device"
    )
    inventory = operations.add_parser(
        "inventory",
        help="list Saved versions and recovery requirements without installing",
    )
    purge = operations.add_parser(
        "purge", help="purge archived bytes displaced by a Done restore"
    )
    status = operations.add_parser(
        "status", help="inspect local backup receipts and coverage for the current Save"
    )
    plan = operations.add_parser(
        "plan", help="preview current backup coverage, work and archive limits"
    )
    from . import cli_storage

    cli_storage.configure(
        operations.add_parser(
            "storage", help="inspect capacity, backup dependencies and unrooted objects"
        )
    )
    track = operations.add_parser(
        "track", help="record the exact dependency of a verified older archive"
    )
    retire = operations.add_parser(
        "retire",
        help="replace a local archive receipt with a newer full backup or Save ranges",
    )
    retire.add_argument(
        "--retire-manifest",
        type=CiphertextId.from_hex,
        required=True,
        metavar="OLD",
        help="exact manifest to retire from this Store's active backup coverage",
    )
    retire.add_argument(
        "--also-replace-with",
        action="append",
        nargs=2,
        default=[],
        metavar=("RANGE_ARCHIVE", "MANIFEST"),
        help="include another standalone range and its pinned manifest (repeatable)",
    )
    plan.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    for operation in (plan, create):
        operation.set_defaults(space=None)
        operation.add_argument(
            "--from-save",
            type=int,
            metavar="FIRST",
            help="start a standalone private Save range in this Space",
        )
        operation.add_argument(
            "--through-save",
            type=int,
            metavar="LAST",
            help="include this last Save in the standalone range",
        )
    status.add_argument(
        "--space",
        type=WorkspaceId.from_hex,
        help="inspect a different Space in this repository",
    )
    status.add_argument(
        "--save", type=int, help="check an exact Save number in this Space"
    )
    status.add_argument(
        "--storage",
        action="store_true",
        help="show space available on the Store filesystem",
    )
    status_keys = status.add_mutually_exclusive_group()
    status_keys.add_argument(
        "--key",
        type=os.fsencode,
        dest="backup_request",
        help="inspect one request instead of the latest",
    )
    status_keys.add_argument("--key-hex", dest="backup_request", type=bytes.fromhex)
    status.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    for operation in (create, recover, inventory, purge, track, retire):
        operation.add_argument("archive", type=Path)
        if operation not in (track, retire):
            operation.add_argument(
                "--base",
                type=Path,
                metavar="FULL_ARCHIVE",
                help="full archive required by an incremental backup",
            )
        operation.add_argument("--recovery-key", type=Path, required=True)
        operation.add_argument(
            "--receipt-key",
            type=_public_key,
            metavar="KEY",
            required=True,
            help="trusted Ed25519 public key as hex or an OpenSSH .pub file",
        )
        operation.add_argument(
            "--json",
            dest="json",
            action="store_true",
            default=argparse.SUPPRESS,
        )
    create_keys = create.add_mutually_exclusive_group(required=True)
    create_keys.add_argument(
        "--key", type=os.fsencode, help="stable backup request key"
    )
    create_keys.add_argument(
        "--key-hex",
        dest="key",
        type=bytes.fromhex,
        help="exact request key from backup status",
    )
    create.add_argument(
        "--signer-socket",
        type=Path,
        required=True,
        help="absolute SSH agent socket path",
    )
    create.add_argument(
        "--progress",
        action="store_true",
        help="show encrypted backup progress on stderr",
    )
    create.add_argument(
        "--base-manifest",
        type=CiphertextId.from_hex,
        metavar="MANIFEST",
        help="independently recorded manifest of the verified full --base archive",
    )
    for operation in (recover, inventory, purge, track, retire):
        operation.add_argument(
            "--manifest",
            type=CiphertextId.from_hex,
            required=True,
            help="manifest ID recorded independently of the archive",
        )
    inventory.add_argument(
        "--space", type=WorkspaceId.from_hex, help="list Saves from one archived Space"
    )
    inventory.add_argument(
        "--after",
        type=SaveReference.parse,
        metavar="REFERENCE",
        help="continue after the exact reference shown by the previous page",
    )
    inventory.add_argument(
        "--limit", type=int, default=20, help="Saves per page (1–100)"
    )
    recover.add_argument(
        "--peer-checkpoint",
        type=Path,
        help="matching incremental shared-history bundle",
    )
    trust_arguments(recover)
    recover.add_argument("--root", type=bytes.fromhex)
    recover.add_argument("--epoch", type=EpochId.from_hex)
    recover.add_argument("--record", type=RecordId.from_hex)
    recover.add_argument("--policy", type=RecordId.from_hex)
    recover.add_argument("--operation", type=RestoreOperationId.from_hex)
    recover.add_argument("--state", type=SnapshotId.from_hex)
    selection = recover.add_mutually_exclusive_group()
    selection.add_argument(
        "--save",
        type=SaveReference.parse,
        metavar="REFERENCE",
        help="recover one exact private Save",
    )
    selection.add_argument(
        "--current",
        type=Path,
        metavar="DIRECTORY",
        help="open the archived current Save in a new attached checkout",
    )
    recover.add_argument(
        "--space",
        type=WorkspaceId.from_hex,
        metavar="SPACE",
        help="choose an archived Space for --current",
    )
    recover.add_argument(
        "--progress", action="store_true", help="show recovery progress on stderr"
    )
    purge.add_argument("--archive-key", type=os.fsencode, required=True)
    purge.add_argument(
        "--key", type=os.fsencode, required=True, help="original restore request key"
    )
    purge.add_argument("--space", type=WorkspaceId.from_hex)
    purge.add_argument(
        "--confirm-quiesced",
        action="store_true",
        required=True,
        help="authorize permanent purge after all workspace writers have stopped",
    )


def _recovery_key(path: Path, scope: ArchiveScope, *, create: bool) -> bytes:
    operation = provision_recovery_key if create else load_recovery_key
    try:
        with _fd(os.open(path.parent, _DIR)) as parent:
            return operation(
                parent,
                os.fsencode(path.name),
                replace(scope, kind=ArchiveBlobKind.RECOVERY_KEY),
            )
    except FileNotFoundError as error:
        if create:
            raise
        raise ContentError(
            Code.UNAVAILABLE,
            "Offline recovery key is unavailable. Supply the original file with --recovery-key.",
        ) from error


def _readback(
    artifact: ArchiveArtifact,
    *,
    manifest: CiphertextId,
    receipt_key: bytes,
    key_path: Path,
) -> _Readback:
    completion = artifact.completion
    require(
        completion.manifest == manifest,
        Code.INTEGRITY,
        "archive differs from pinned manifest",
    )
    verify_ed25519(receipt_key, completion.signing_bytes(), artifact.signature)
    recovery = _recovery_key(key_path, completion.scope, create=False)
    epoch_key = recover_epoch_key(
        replace(completion.scope, kind=ArchiveBlobKind.RECOVERY_KEY),
        recovery,
        artifact.wrapped,
    )
    catalog = _read_manifest(
        completion.scope,
        epoch_key,
        manifest,
        artifact.encrypted_manifest,
        artifact.read,
    )
    return _Readback(recovery, epoch_key, catalog)


def _paths(args: argparse.Namespace) -> tuple[Path, Path]:
    key = checked_path(args.recovery_key.absolute())
    return _archive_path(args.archive, key), key


def _archive_path(path: Path, key: Path) -> Path:
    archive = checked_path(path.absolute())
    if key in (archive, *archive.parents) or archive in key.parents:
        raise ValueError("keep the recovery key outside the archive directory")
    return archive


@contextmanager
def _open_base(
    path: Path | None,
    manifest: CiphertextId | None,
    *,
    archive: Path,
    key: Path,
    receipt_key: bytes,
) -> Iterator[ArchiveBase | None]:
    if path is None:
        if manifest is not None:
            raise ContentError(
                Code.UNAVAILABLE,
                f"Incremental backup needs base manifest {manifest.hex()}. "
                "Supply the verified full archive with --base.",
            )
        yield None
        return
    if manifest is None:
        raise ValueError(
            "--base requires --base-manifest when creating an incremental backup"
        )
    path = checked_path(path.absolute())
    if path.is_relative_to(archive) or archive.is_relative_to(path):
        raise ValueError(
            "keep the base and incremental archive in separate directories"
        )
    if key.is_relative_to(path) or path.is_relative_to(key):
        raise ValueError("keep the recovery key outside the base archive directory")
    with ExitStack() as stack:
        try:
            base = stack.enter_context(open_archive(path))
        except FileNotFoundError as error:
            raise ContentError(
                Code.UNAVAILABLE,
                f"Base archive {manifest.hex()} is unavailable or incomplete at {path}. "
                "Reconnect the destination or supply the verified full archive with --base.",
            ) from error
        readback = _readback(
            base, manifest=manifest, receipt_key=receipt_key, key_path=key
        )
        require(
            readback.catalog.version == 3,
            Code.UNSUPPORTED,
            "Incremental backups require a full segmented archive as their base.",
        )
        yield ArchiveBase(
            manifest,
            base.completion.scope,
            readback.epoch_key,
            readback.catalog,
            base.read,
        )


def _status(args: argparse.Namespace) -> dict[str, object]:
    if args.backup_request is not None:
        _key(args.backup_request)
    with GovernedWorkflowReader.open(args.store, args.repository) as reader:
        metadata = reader._metadata
        with metadata._reader(), metadata._connection() as db:
            db.execute("BEGIN")
            cursor = metadata._state(db, args.space).cursor
            selected = cursor if args.save is None else CaptureId(args.space, args.save)
            current = None if selected is None else metadata._capture(db, selected)
            request = db.execute(
                """
                SELECT r.key, r.generation, u.manifest, c.generation IS NOT NULL,
                       (SELECT max(p.seq) FROM archive_save_pin p
                         WHERE p.generation=r.generation AND p.space=?)
                  FROM archive_request r LEFT JOIN archive_upload u USING(generation)
                  LEFT JOIN archive_receipt c USING(generation)
                 WHERE ? IS NULL OR r.key=? ORDER BY r.generation DESC LIMIT 1
                """,
                (args.space.raw, args.backup_request, args.backup_request),
            ).fetchone()
            retired = (
                None
                if request is None
                else archive_lifecycle.replacement_for(db, request[1])
            )
            active = archive_lifecycle.active_receipts(db)
            previous = db.execute(
                f"""
                SELECT p.seq,p.snapshot,u.manifest FROM archive_save_pin p
                  JOIN {active} c USING(generation) JOIN archive_upload u USING(generation)
                 WHERE p.space=? ORDER BY p.generation DESC,p.seq DESC LIMIT 1
                """,
                (args.space.raw,),
            ).fetchone()
            cover = (
                None
                if current is None
                else db.execute(
                    f"""
                SELECT u.manifest FROM archive_save_pin p JOIN {active} c USING(generation)
                  JOIN archive_upload u USING(generation)
                 WHERE p.space=? AND p.seq=? AND p.snapshot=? ORDER BY p.generation DESC LIMIT 1
                """,
                    (args.space.raw, current.identity.sequence, current.snapshot.raw),
                ).fetchone()
            )
            retained = db.execute(
                "SELECT count(*) FROM (SELECT 1 FROM save LIMIT ?)",
                (archive_limits.SAVES + 1,),
            ).fetchone()[0]
    result: dict[str, object] = {
        "status": "BackupStatus",
        "save": None if current is None else current.identity.sequence,
        "state": None if current is None else current.snapshot.hex(),
        "covering_manifest": None if cover is None else cover[0].hex(),
        "request": None,
        "latest_verified": None
        if previous is None
        else {
            "save": previous[0],
            "state": previous[1].hex(),
            "manifest": previous[2].hex(),
        },
    }
    if request is not None:
        key, generation, manifest, completed, saved = request
        result["request"] = {
            "state": "Retired"
            if retired is not None
            else "Verified"
            if completed
            else "UploadRecorded"
            if manifest is not None
            else "Prepared",
            "key_hex": key.hex(),
            "generation": generation,
            "save": saved,
            "manifest": None if manifest is None else manifest.hex(),
        }
    if args.storage:
        filesystem = os.statvfs(args.store)
        result["available_bytes"] = filesystem.f_bavail * filesystem.f_frsize
    if retained > archive_limits.SAVES:
        result["new_archive_blocked"] = (
            f"A new whole-Store backup would exceed the {archive_limits.SAVES:,}-Save archive limit. "
            "Existing receipts still identify the covered Saves."
        )
    return result


def _bind_destination(
    store: GovernedWorkflowStore,
    request: bytes,
    archive: Path,
    key: Path,
    base: CiphertextId | None,
    selection: archive_range.SaveRange | None,
) -> None:
    _key(request)
    directory = store._metadata.path.parent / "backup-requests"
    cli_context._private_directory(directory)
    name = hashlib.sha256(request).hexdigest().encode("ascii")
    inputs: list[codec.Value] = [os.fsencode(archive), os.fsencode(key)]
    if base is not None:
        inputs.append(base.raw)
    if selection is not None:
        inputs.append(selection.encode(store._metadata.repository))
    expected = hashlib.sha256(codec.encode(inputs)).digest()
    with _fd(os.open(directory, _DIR)) as bound:
        cli_context._publish_locator(bound, name, expected)
        if cli_context._read_small(bound, name, private=True) != expected:
            raise StoreError(
                "RequestMismatch", "original backup paths, base and Save range required"
            )
        os.fsync(bound)


def _create(
    args: argparse.Namespace,
    archive: Path,
    key: Path,
    base: ArchiveBase | None,
    selection: archive_range.SaveRange | None,
) -> dict[str, object]:
    project = args.context_root
    if any(project in path.parents for path in (archive, key)) or project == archive:
        raise ValueError(
            "place both the archive and recovery key outside the workspace"
        )
    if any(args.store in path.parents for path in (archive, key)):
        raise ValueError(
            "place both the archive and recovery key outside the private store"
        )
    signer = ssh_agent_signer(args.signer_socket, args.receipt_key)
    repository = args.repository
    scope = ArchiveScope(
        AccountId(
            hashlib.sha256(
                b"yeokcham/cli/archive/account/v1\0" + repository.raw
            ).digest()
        ),
        repository,
        ArchiveEpochId(
            hashlib.sha256(b"yeokcham/cli/archive/epoch/v1\0" + args.key).digest()
        ),
        ArchiveBlobKind.MANIFEST,
    )
    base_manifest = None if base is None else base.manifest
    if base is not None:
        require(
            (base.scope.repository, base.scope.account) == (repository, scope.account),
            Code.INTEGRITY,
            "backup base names a different account or repository",
        )
    with GovernedWorkflowStore.open(args.store, repository) as store:
        _bind_destination(store, args.key, archive, key, base_manifest, selection)
        prepared = store.prepare_archive(
            args.key,
            scope,
            signer.public_key,
            base_manifest=base_manifest,
            selection=selection,
        )
        if not archive.exists():
            recovery = _recovery_key(key, prepared.scope, create=True)
            try:
                write_archive(
                    archive,
                    store,
                    prepared,
                    args.key,
                    recovery,
                    signer,
                    _report if args.progress else None,
                    base,
                )
            except OSError as error:
                if error.errno not in (errno.ENOSPC, errno.EDQUOT):
                    raise
                raise StoreError(
                    "StorageFull",
                    "Backup destination is full. Free space there and retry with "
                    "the original archive path, recovery key and backup request key.",
                ) from error
        with _fd(os.open(archive.parent, _DIR)) as parent:
            os.fsync(parent)
        with open_archive(archive) as artifact:
            completion = artifact.completion
            require(
                (completion.scope, completion.generation)
                == (prepared.scope, prepared.generation),
                Code.INTEGRITY,
                "directory contains a different backup request",
            )
            readback = _readback(
                artifact,
                manifest=completion.manifest,
                receipt_key=signer.public_key,
                key_path=key,
            )
            require(
                readback.history == prepared.history
                and readback.catalog.base_manifest == base_manifest
                and (readback.catalog.version == archive_range.CATALOG_VERSION)
                == (selection is not None),
                Code.INTEGRITY,
                "backup differs from pinned history",
            )
            reused = (
                0
                if base is None
                else sum(
                    base.catalog.objects.get(identity) == ref
                    for identity, ref in readback.catalog.objects.items()
                )
            )
            store.begin_archive_upload(args.key, completion.manifest)
            verified = store.complete_archive(
                args.key,
                signature=artifact.signature,
                epoch_key=readback.epoch_key,
                encrypted_manifest=artifact.encrypted_manifest,
                read=artifact.read,
                recheck=True,
                base=base,
            )
            shared = None
            if selection is None:
                image = read_archive_metadata(
                    completion.scope,
                    readback.epoch_key,
                    readback.catalog,
                    artifact.read,
                )
                with archive_image(image, repository) as (db, _):
                    shared = archived_shared_record(db)
    return {
        "status": "Backed up",
        "archive": str(archive),
        "manifest": completion.manifest.hex(),
        "generation": completion.generation,
        "objects": verified.objects,
        "saves": len(readback.history.saves),
        "receipt_key": signer.public_key.hex(),
        **({} if selection is None else {"save_range": selection.fields()}),
        **({} if shared is None else {"shared_record": shared.hex()}),
        **(
            {}
            if base_manifest is None
            else {
                "base_manifest": base_manifest.hex(),
                "reused_objects": reused,
                "new_objects": verified.objects - reused,
            }
        ),
    }


def _report(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _save_range(args: argparse.Namespace) -> archive_range.SaveRange | None:
    first, last = args.from_save, args.through_save
    if first is None and last is None:
        return None
    if first is None or last is None:
        raise ValueError("a Save range requires both --from-save and --through-save")
    return archive_range.SaveRange(args.space, first, last)


def _plan(
    args: argparse.Namespace, selection: archive_range.SaveRange | None
) -> dict[str, object]:
    with GovernedWorkflowReader.open(args.store, args.repository) as reader:
        metadata = reader._metadata
        with metadata._reader(), metadata._connection() as db:
            db.execute("BEGIN")
            where = ""
            bindings: tuple[bytes | int, ...] = ()
            selected: tuple[ArchivedSave, ...] = ()
            if selection is not None:
                selected = saved_range(db, selection)
                where = "WHERE s.space=? AND s.seq BETWEEN ? AND ?"
                bindings = (selection.space.raw, selection.first, selection.last)
            counts = db.execute(
                f"""SELECT count(*),coalesce(sum(NOT EXISTS (
                       SELECT 1 FROM archive_save_pin p
                         JOIN {archive_lifecycle.active_receipts(db)} r USING(generation)
                       WHERE (p.space,p.seq,p.snapshot)=(s.space,s.seq,s.snapshot)
                   )),0) FROM save s {where}""",
                bindings,
            ).fetchone()
            if selection is None:
                metadata_bytes = (
                    db.execute("PRAGMA page_count").fetchone()[0]
                    * db.execute("PRAGMA page_size").fetchone()[0]
                )
                space_rows = db.execute(
                    "SELECT space,min(seq),max(seq),count(*) FROM save GROUP BY space ORDER BY space LIMIT 4097"
                ).fetchall()
                request_count = db.execute(
                    "SELECT count(*) FROM save_request"
                ).fetchone()[0]
            else:
                metadata_bytes = len(selection.encode(args.repository))
                space_rows = [
                    (
                        selection.space.raw,
                        selection.first,
                        selection.last,
                        len(selected),
                    )
                ]
                request_count = 0
            result: dict[str, object] = {
                "status": "BackupPlan",
                "save_count": counts[0],
                "unprotected": counts[1],
                "metadata_bytes": metadata_bytes,
                "planned_spaces": [
                    {
                        "space": WorkspaceId(raw).hex(),
                        "first": first,
                        "last": last,
                        "count": count,
                    }
                    for raw, first, last, count in space_rows[:4096]
                ],
                "objects": None,
                "object_bytes": None,
                "save_limit": archive_limits.SAVES,
                "object_limit": archive_limits.OBJECTS,
                "object_byte_limit": archive_limits.OBJECT_BYTES,
                "metadata_byte_limit": archive_limits.IMAGE_BYTES,
                "blocked": None,
                "save_request_count": request_count,
                "save_request_limit": archive_limits.SAVE_REQUESTS,
            }
            if selection is not None:
                result["save_range"] = selection.fields()
            if counts[0] > archive_limits.SAVES:
                result["blocked"] = (
                    f"Retained history exceeds the {archive_limits.SAVES:,}-Save archive limit."
                )
            elif len(space_rows) > 4096:
                result["blocked"] = (
                    "Retained history exceeds the 4,096-Space archive limit."
                )
            elif metadata_bytes > archive_limits.IMAGE_BYTES:
                result["blocked"] = (
                    "Store metadata exceeds the segmented archive budget."
                )
            else:
                try:
                    footprint, _ = walk_segmented_objects(
                        retained_roots(db, metadata.profile)
                        if selection is None
                        else tuple(dict.fromkeys(save.state for save in selected)),
                        metadata._files.read,
                        lambda *_: None,
                    )
                except ContentError as error:
                    if error.code is not Code.RESOURCE_LIMIT:
                        raise
                    result["blocked"] = str(error)
                else:
                    result["objects"] = footprint.objects
                    result["object_bytes"] = footprint.unique_bytes
            return result


def _exact_archived_save(
    repo: RepositoryId, history: ArchiveHistory, reference: SaveReference
) -> ArchivedSave:
    require(
        reference.repository == repo,
        Code.UNAVAILABLE,
        "Save reference belongs to a different repository than this archive",
    )
    selected = next(
        (row for row in history.saves if row.capture == reference.capture), None
    )
    if selected is None:
        raise ContentError(Code.UNAVAILABLE, "exact Save is absent from this archive")
    require(
        selected.state == reference.state,
        Code.INTEGRITY,
        "Save reference State differs from the archived Save",
    )
    return selected


def _archive_layout(
    artifact: ArchiveArtifact, readback: _Readback, *, inspect_review: bool = False
) -> ArchivedLayout:
    completion = artifact.completion
    metadata = read_archive_metadata(
        completion.scope, readback.epoch_key, readback.catalog, artifact.read
    )
    return inspect_archive_layout(
        metadata,
        completion.scope.repository,
        readback.history,
        set(readback.catalog.objects),
        completion.manifest,
        inspect_review=inspect_review,
        ranged=readback.catalog.version == archive_range.CATALOG_VERSION,
    )


def _current_reference(
    artifact: ArchiveArtifact, readback: _Readback, space: WorkspaceId | None
) -> tuple[SaveReference, RecordId | None]:
    layout = _archive_layout(artifact, readback)
    cursors = {
        item.cursor
        for item in layout.spaces
        if (space is None or item.workspace == space) and item.cursor is not None
    }
    if not cursors:
        raise ContentError(
            Code.UNAVAILABLE, "no current Save in the selected archived Space"
        )
    if len(cursors) != 1:
        raise ContentError(
            Code.UNAVAILABLE,
            "Archive has multiple current Saves. Run backup inventory, then add --space SPACE.",
        )
    cursor = next(iter(cursors))
    row = next(
        (item for item in readback.history.saves if item.capture == cursor), None
    )
    if row is None:
        raise ContentError(Code.INTEGRITY, "archived Space cursor lacks an exact Save")
    return (
        SaveReference(artifact.completion.scope.repository, row.capture, row.state),
        layout.shared_record,
    )


def _publish_recovered(
    store: GovernedWorkflowStore, space: WorkspaceId, packet: SnapshotPacket, key: bytes
) -> SaveReference:
    frames = dict(packet.objects)
    metadata = store._metadata
    with metadata._writer(space):
        # The packet has already proved the exact closure. Publish its named
        # frames directly and let Save verify the retained closure before commit.
        saved = metadata._append_capture_locked(
            space,
            packet.state,
            frames.get,
            expected=SpaceState(space, 0, None, 0),
            key=key,
            reuse_existing=True,
            observed_objects=tuple(frames),
        )
    return SaveReference(metadata.repository, saved.capture, saved.snapshot)


def _recover_checkout(
    args: argparse.Namespace,
    source: SaveReference,
    packet: SnapshotPacket,
    progress: Callable[[str], None] | None,
) -> dict[str, object]:
    from .attachment_reader import RecordedPhase

    context, token, staging = cli_context._checkout(args.current, source.repository)
    root = context.root
    if not context.store.exists():
        cli_context._initialize_store(context)
    key = (
        b"yeokcham/cli/recovered-checkout/v1\0"
        + hashlib.sha256(source.fork_key()).digest()
    )
    with GovernedWorkflowStore.open(context.store, context.repository) as store:
        store.register_workspace(context.space)
        metadata = store._metadata
        with metadata._reader(), metadata._connection() as db:
            attachment = metadata._claim_evidence(db, context.space)
            replayed = (
                attachment is not None and attachment.phase is RecordedPhase.ACTIVATION
            )
        if progress is not None:
            progress(
                "Checking the recovered checkout."
                if replayed
                else "Installing the selected Save."
            )
        reference = _publish_recovered(store, context.space, packet, key)
        if progress is not None and not replayed:
            progress("Attaching the checkout.")
        store._attach(
            context.space,
            parent=root.parent,
            staging=staging,
            leaf=os.fsencode(root.name),
            key=key,
            token=token,
            initial=reference.state,
        )
        store.enroll_rebind(context.space)
        store.register_managed(context.space)
    args.space = context.space
    return {
        "status": "Recovered checkout",
        "path": str(root),
        "archive_reference": str(source),
        "reference": str(reference),
        "state": reference.state.hex(),
        "replayed": replayed,
    }


def _inventory(
    args: argparse.Namespace, artifact: ArchiveArtifact, readback: _Readback
) -> dict[str, object]:
    if not 1 <= args.limit <= 100:
        raise ValueError("archive inventory page requires a limit of 1..100")
    check_runtime_build()
    completion = artifact.completion
    repo = completion.scope.repository
    args.repository = repo
    history = readback.history
    layout = _archive_layout(artifact, readback, inspect_review=True)
    cursors = {space.workspace: space.cursor for space in layout.spaces}
    require(
        args.space is None or args.space in cursors,
        Code.UNAVAILABLE,
        "Space is absent from this archive",
    )
    rows = [
        row
        for row in history.saves
        if args.space is None or row.capture.workspace == args.space
    ]
    start = 0
    if args.after is not None:
        previous = _exact_archived_save(repo, history, args.after)
        if previous not in rows:
            raise ValueError("--after must name a Save in the selected Space")
        start = rows.index(previous) + 1
    displayed = rows[start : start + args.limit]

    def reference(row: ArchivedSave) -> str:
        return str(SaveReference(repo, row.capture, row.state))

    return {
        "status": "ArchiveInventory",
        "manifest": completion.manifest.hex(),
        **(
            {}
            if readback.catalog.base_manifest is None
            else {
                "base_manifest": readback.catalog.base_manifest.hex(),
            }
        ),
        "generation": completion.generation,
        "space_count": len(cursors),
        "save_count": len(history.saves),
        "matched_save_count": len(rows),
        "shared_record": None
        if layout.shared_record is None
        else layout.shared_record.hex(),
        "whole_history_limit": layout.whole_history_limit,
        **(
            {}
            if layout.save_range is None
            else {"save_range": layout.save_range.fields()}
        ),
        "pending_review": [record.hex() for record in layout.pending_review[:20]],
        "more_pending_review": len(layout.pending_review) > 20,
        "object_data_verified": False,
        "saves": [
            {
                "space": row.capture.workspace.hex(),
                "save": row.capture.sequence,
                "archived_current": cursors[row.capture.workspace] == row.capture,
                "reference": reference(row),
            }
            for row in displayed
        ],
        "next_after": reference(displayed[-1])
        if start + len(displayed) < len(rows)
        else None,
    }


def _recover(
    args: argparse.Namespace,
    artifact: ArchiveArtifact,
    readback: _Readback,
    base: ArchiveBase | None,
) -> dict[str, object]:
    progress = _report if args.progress else None
    ranged = readback.catalog.version == archive_range.CATALOG_VERSION
    if ranged:
        require(
            args.operation is None
            and (args.save is not None or args.current is not None),
            Code.UNSUPPORTED,
            "A Save range supports recovery with --save or --current. Use backup inventory to list its Saves.",
        )
    completion = artifact.completion
    args.repository = completion.scope.repository
    history = readback.history
    context = cli_context.Context(Path.cwd(), args.repository, WorkspaceId(bytes(16)))
    recover_input: _RecoveryInputs = {
        "expected_completion": completion,
        "trusted_receipt_key": args.receipt_key,
        "signature": artifact.signature,
        "recovery_key": readback.recovery_key,
        "wrapped_key": artifact.wrapped,
        "expected": history,
        "encrypted_manifest": artifact.encrypted_manifest,
        "read": artifact.read,
        "base": base,
    }
    if args.trust is not None:
        if any(
            value is not None
            for value in (args.root, args.epoch, args.record, args.policy)
        ):
            raise ValueError(
                "choose either a trust reference or the four individual peer pins"
            )
        require(
            args.trust.repository == args.repository,
            Code.INTEGRITY,
            "peer trust reference belongs to a different repository than this archive",
        )
        args.root, args.epoch, args.record, args.policy = (
            args.trust.root,
            args.trust.epoch,
            args.trust.record,
            args.trust.policy,
        )
    peer = {
        "--peer-checkpoint": args.peer_checkpoint,
        "--root": args.root,
        "--epoch": args.epoch,
        "--record": args.record,
        "--policy": args.policy,
    }
    missing = [flag for flag, value in peer.items() if value is None]
    if missing and len(missing) < len(peer):
        raise ValueError(
            "provide the remaining independently verified peer checkpoint inputs "
            + ", ".join(missing)
        )
    if (args.operation is None) != (args.state is None):
        raise ValueError("recover a displaced State with both --operation and --state")
    if args.space is not None and args.current is None:
        raise ValueError("--space requires --current for recovery")
    if args.operation is not None and (
        args.save is not None or args.current is not None
    ):
        raise ValueError("choose --save, --current, or one retained restore State")
    selective = (
        args.operation is not None or args.save is not None or args.current is not None
    )
    if selective and args.peer_checkpoint is not None:
        raise ValueError("recover a selected State separately from peer history")
    if args.current is not None:
        source, shared = _current_reference(artifact, readback, args.space)
        if progress is not None:
            progress(
                "Verifying the last Save in the archive range."
                if ranged
                else "Verifying the archived current Save."
            )
        packet = recover_archived_save(capture=source.capture, **recover_input)
        cli_context._private_directory(cli_context.state_root())
        cli_context._private_directory(context.store.parent)
        checkout = _recover_checkout(args, source, packet, progress)
        if ranged:
            checkout["range_archive"] = True
        if shared is not None:
            checkout["archived_shared_record"] = shared.hex()
        return checkout
    cli_context._private_directory(cli_context.state_root())
    cli_context._private_directory(context.store.parent)
    if selective:
        if progress is not None:
            progress("Verifying the selected State.")
        if args.save is not None:
            source = args.save
            _exact_archived_save(args.repository, history, source)
            rescued = recover_archived_save(capture=source.capture, **recover_input)
            selection = b"save\0" + hashlib.sha256(source.fork_key()).digest()
        else:
            rescued = recover_archived_restore(
                operation=args.operation, snapshot=args.state, **recover_input
            )
            selection = args.operation.raw + rescued.state.raw
        if progress is not None:
            progress("Installing the selected State.")
        if not context.store.exists():
            cli_context._initialize_store(context)
        operation = b"yeokcham/cli/rescued-state/v1\0" + selection
        space = WorkspaceId(hashlib.sha256(operation).digest()[:16])
        with GovernedWorkflowStore.open(context.store, args.repository) as store:
            store.register_workspace(space)
            reference = _publish_recovered(store, space, rescued, operation)
        return {
            "status": "Recovered Save"
            if args.save is not None
            else "Recovered working State",
            "reference": str(reference),
        }
    if args.peer_checkpoint is not None:
        with open_incremental(str(args.peer_checkpoint)) as (header, fetch):
            pins = ArchivedPeerHistory(
                header, fetch, args.root, args.record, args.epoch, args.policy
            )
            spaces = install_archive_history(
                context.store,
                managed=True,
                peer=pins,
                progress=progress,
                **recover_input,
            )
    else:
        spaces = install_archive_history(
            context.store, managed=True, progress=progress, **recover_input
        )
    originals = {
        row.capture: str(SaveReference(args.repository, row.capture, row.state))
        for row in history.saves
    }
    return {
        "status": "Recovered history",
        "manifest": completion.manifest.hex(),
        "saves": list(originals.values()),
        "current": [originals[row.cursor] for row in spaces if row.cursor is not None],
        **({} if args.record is None else {"shared_record": args.record.hex()}),
    }


def run(args: argparse.Namespace) -> dict[str, object]:
    if args.backup_mode == "status":
        return _status(args)
    if args.backup_mode == "plan":
        return _plan(args, _save_range(args))
    if args.backup_mode == "storage":
        from . import cli_storage

        return cli_storage.inspect(args)
    archive, key = _paths(args)
    if args.backup_mode == "create":
        selection = _save_range(args)
        if selection is not None and (
            args.base is not None or args.base_manifest is not None
        ):
            raise ValueError(
                "a Save range is standalone. Omit --base and --base-manifest"
            )
        with _open_base(
            args.base,
            args.base_manifest,
            archive=archive,
            key=key,
            receipt_key=args.receipt_key,
        ) as base:
            return _create(args, archive, key, base, selection)
    if args.backup_mode == "recover" and args.progress:
        _report("Checking the archive receipt and recovery key.")
    with ExitStack() as stack:
        artifact = stack.enter_context(open_archive(archive))
        readback = _readback(
            artifact, manifest=args.manifest, receipt_key=args.receipt_key, key_path=key
        )
        if args.backup_mode in ("track", "retire"):
            from . import cli_storage

            if args.backup_mode == "track":
                return cli_storage.track_archive(args, artifact, readback.catalog)
            replacements = [(artifact, readback.catalog, readback.epoch_key)]
            for path, manifest in args.also_replace_with:
                extra = stack.enter_context(
                    open_archive(_archive_path(Path(path), key))
                )
                checked = _readback(
                    extra,
                    manifest=CiphertextId.from_hex(manifest),
                    receipt_key=args.receipt_key,
                    key_path=key,
                )
                replacements.append((extra, checked.catalog, checked.epoch_key))
            return cli_storage.retire_archive(args, replacements)
        manifest = readback.catalog.base_manifest
        if args.base is not None and manifest is None:
            raise ValueError("this archive has no backup base")
        base = stack.enter_context(
            _open_base(
                args.base,
                manifest,
                archive=archive,
                key=key,
                receipt_key=args.receipt_key,
            )
        )
        require_archive_base(artifact.completion.scope, readback.catalog, base)
        if args.backup_mode == "recover":
            return _recover(args, artifact, readback, base)
        if args.backup_mode == "inventory":
            return _inventory(args, artifact, readback)
        require(
            readback.catalog.version != archive_range.CATALOG_VERSION,
            Code.UNSUPPORTED,
            "A Save range cannot authorize purge of a restore operation.",
        )
        require(
            artifact.completion.scope.repository == args.repository,
            Code.INTEGRITY,
            "backup names a different repository",
        )
        with GovernedWorkflowStore.open(args.store, args.repository) as store:
            result = retire_restore_stage(
                store,
                args.space,
                key=args.key,
                archive_key=args.archive_key,
                epoch_key=readback.epoch_key,
                encrypted_manifest=artifact.encrypted_manifest,
                read=artifact.read,
                base=base,
                purge=True,
                quiesced=args.confirm_quiesced,
                quarantine_first=True,
            )
    return {
        "status": result.status,
        "operation": result.operation.hex(),
        "archive_manifest": result.archive.hex(),
        "retained_working_state": result.working.hex(),
        "retained_stage_state": result.retained.hex(),
    }
