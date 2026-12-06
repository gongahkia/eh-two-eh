"""Back up, recover and retire workspace data through the archive protocol."""

import argparse
import errno
import hashlib
import os
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TypedDict

from . import cli_context, codec
from .archive_artifact import ArchiveArtifact, open_archive, write_archive
from .archive_coverage import ArchiveHistory, CiphertextId, _read_manifest
from .archive_crypto import AccountId, ArchiveBlobKind, ArchiveEpochId, ArchiveScope
from .archive_install import ArchivedPeerHistory, install_archive_history
from .archive_receipt import (
    ArchiveCompletion,
    recover_archived_restore,
    recover_archived_save,
    verify_completed_history_coverage,
)
from .archive_recovery_key import (
    load_recovery_key,
    provision_recovery_key,
    recover_epoch_key,
)
from .authority_bundle import EpochId
from .detached_store import SpaceState
from .errors import Code, ContentError, require
from .governed_workflow_store import GovernedWorkflowReader, GovernedWorkflowStore
from .identities import CaptureId, RecordId, SnapshotId, WorkspaceId
from .object_files import StoreError, checked_path
from .observation import _fd
from .private_store import _key
from .reference_incremental_io import _DIR, open_incremental
from .reference_workflow_cli import _public_key
from .restore_operation_progress import RestoreOperationId
from .restore_stage_retirement import retire_restore_stage
from .save_reference import SaveReference
from .signing_provider import verify_ed25519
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
    purge = operations.add_parser(
        "purge", help="purge archived bytes displaced by a Done restore"
    )
    status = operations.add_parser(
        "status", help="inspect local backup receipts and coverage for the current Save"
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
    for operation in (create, recover, purge):
        operation.add_argument("archive", type=Path)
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
    recover.add_argument("--manifest", type=CiphertextId.from_hex, required=True)
    recover.add_argument("--peer-checkpoint", type=Path)
    recover.add_argument("--root", type=bytes.fromhex)
    recover.add_argument("--epoch", type=EpochId.from_hex)
    recover.add_argument("--record", type=RecordId.from_hex)
    recover.add_argument("--policy", type=RecordId.from_hex)
    recover.add_argument("--operation", type=RestoreOperationId.from_hex)
    recover.add_argument("--state", type=SnapshotId.from_hex)
    recover.add_argument("--save", type=SaveReference.parse, metavar="REFERENCE")
    recover.add_argument(
        "--progress", action="store_true", help="show recovery progress on stderr"
    )
    purge.add_argument("--manifest", type=CiphertextId.from_hex, required=True)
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
) -> tuple[bytes, bytes, ArchiveHistory]:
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
    _, history, _, _ = _read_manifest(
        completion.scope, epoch_key, manifest, artifact.encrypted_manifest
    )
    return recovery, epoch_key, history


def _paths(args: argparse.Namespace) -> tuple[Path, Path]:
    archive = checked_path(args.archive.absolute())
    key = checked_path(args.recovery_key.absolute())
    if key in (archive, *archive.parents) or archive in key.parents:
        raise ValueError("keep the recovery key outside the archive directory")
    return archive, key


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
            previous = db.execute(
                """
                SELECT p.seq,p.snapshot,u.manifest FROM archive_save_pin p
                  JOIN archive_receipt c USING(generation) JOIN archive_upload u USING(generation)
                 WHERE p.space=? ORDER BY p.generation DESC,p.seq DESC LIMIT 1
                """,
                (args.space.raw,),
            ).fetchone()
            cover = (
                None
                if current is None
                else db.execute(
                    """
                SELECT u.manifest FROM archive_save_pin p JOIN archive_receipt c USING(generation)
                  JOIN archive_upload u USING(generation)
                 WHERE p.space=? AND p.seq=? AND p.snapshot=? ORDER BY p.generation DESC LIMIT 1
                """,
                    (args.space.raw, current.identity.sequence, current.snapshot.raw),
                ).fetchone()
            )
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
            "state": "Verified"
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
    return result


def _bind_destination(
    store: GovernedWorkflowStore,
    request: bytes,
    archive: Path,
    key: Path,
) -> None:
    _key(request)
    directory = store._metadata.path.parent / "backup-requests"
    cli_context._private_directory(directory)
    name = hashlib.sha256(request).hexdigest().encode("ascii")
    expected = hashlib.sha256(
        codec.encode([os.fsencode(archive), os.fsencode(key)])
    ).digest()
    with _fd(os.open(directory, _DIR)) as bound:
        cli_context._publish_locator(bound, name, expected)
        if cli_context._read_small(bound, name, private=True) != expected:
            raise StoreError(
                "RequestMismatch", "original backup and recovery key paths required"
            )
        os.fsync(bound)


def _create(args: argparse.Namespace, archive: Path, key: Path) -> dict[str, object]:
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
    with GovernedWorkflowStore.open(args.store, repository) as store:
        _bind_destination(store, args.key, archive, key)
        prepared = store.prepare_archive(args.key, scope, signer.public_key)
        if not archive.exists():
            recovery = _recovery_key(key, scope, create=True)
            try:
                write_archive(archive, store, prepared, args.key, recovery, signer)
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
            _, epoch_key, history = _readback(
                artifact,
                manifest=completion.manifest,
                receipt_key=signer.public_key,
                key_path=key,
            )
            require(
                history == prepared.history,
                Code.INTEGRITY,
                "backup differs from pinned history",
            )
            verified = verify_completed_history_coverage(
                expected_completion=completion,
                trusted_receipt_key=signer.public_key,
                signature=artifact.signature,
                key=epoch_key,
                expected=history,
                encrypted_manifest=artifact.encrypted_manifest,
                read=artifact.read,
            )
            store.begin_archive_upload(args.key, completion.manifest)
            store.complete_archive(
                args.key,
                signature=artifact.signature,
                epoch_key=epoch_key,
                encrypted_manifest=artifact.encrypted_manifest,
                read=artifact.read,
            )
    return {
        "status": "Backed up",
        "archive": str(archive),
        "manifest": completion.manifest.hex(),
        "generation": completion.generation,
        "objects": verified.objects,
        "saves": len(history.saves),
        "receipt_key": signer.public_key.hex(),
    }


def _recover(
    args: argparse.Namespace,
    artifact: ArchiveArtifact,
    key: Path,
) -> dict[str, object]:
    def report(message: str) -> None:
        print(message, file=sys.stderr, flush=True)

    progress = report if args.progress else None
    if progress is not None:
        progress("Checking the archive receipt and recovery key.")
    completion = artifact.completion
    args.repository = completion.scope.repository
    recovery, _, history = _readback(
        artifact,
        manifest=args.manifest,
        receipt_key=args.receipt_key,
        key_path=key,
    )
    context = cli_context.Context(Path.cwd(), args.repository, WorkspaceId(bytes(16)))
    recover_input: _RecoveryInputs = {
        "expected_completion": completion,
        "trusted_receipt_key": args.receipt_key,
        "signature": artifact.signature,
        "recovery_key": recovery,
        "wrapped_key": artifact.wrapped,
        "expected": history,
        "encrypted_manifest": artifact.encrypted_manifest,
        "read": artifact.read,
    }
    peer = (args.peer_checkpoint, args.root, args.epoch, args.record, args.policy)
    if any(value is not None for value in peer) and not all(
        value is not None for value in peer
    ):
        raise ValueError(
            "provide the peer checkpoint together with root, epoch, record and policy"
        )
    if (args.operation is None) != (args.state is None):
        raise ValueError("recover a displaced State with both --operation and --state")
    selective = args.operation is not None or args.save is not None
    if args.operation is not None and args.save is not None:
        raise ValueError("choose one exact Save or one retained restore State")
    if selective and args.peer_checkpoint is not None:
        raise ValueError("recover a selected State separately from peer history")
    cli_context._private_directory(cli_context.state_root())
    cli_context._private_directory(context.store.parent)
    if selective:
        if progress is not None:
            progress("Verifying the selected State.")
        if args.save is not None:
            source = args.save
            require(
                source.repository == args.repository
                and any(
                    row.capture == source.capture and row.state == source.state
                    for row in history.saves
                ),
                Code.UNAVAILABLE,
                "exact Save is absent from this archive",
            )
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
            saved = store.append_capture(
                space,
                rescued.state,
                dict(rescued.objects).get,
                expected=SpaceState(space, 0, None, 0),
                key=operation,
            )
        return {
            "status": "Recovered Save"
            if args.save is not None
            else "Recovered working State",
            "reference": str(
                SaveReference(args.repository, saved.capture, saved.snapshot)
            ),
        }
    if args.peer_checkpoint is not None:
        with open_incremental(str(args.peer_checkpoint)) as (header, fetch):
            pins = ArchivedPeerHistory(
                header, fetch, args.root, args.record, args.epoch, args.policy
            )
            install_archive_history(
                context.store,
                managed=True,
                peer=pins,
                progress=progress,
                **recover_input,
            )
    else:
        install_archive_history(
            context.store, managed=True, progress=progress, **recover_input
        )
    return {
        "status": "Recovered history",
        "manifest": completion.manifest.hex(),
        "saves": [
            str(SaveReference(args.repository, row.capture, row.state))
            for row in history.saves
        ],
    }


def run(args: argparse.Namespace) -> dict[str, object]:
    if args.backup_mode == "status":
        return _status(args)
    archive, key = _paths(args)
    if args.backup_mode == "create":
        return _create(args, archive, key)
    with open_archive(archive) as artifact:
        if args.backup_mode == "recover":
            return _recover(args, artifact, key)
        require(
            artifact.completion.scope.repository == args.repository,
            Code.INTEGRITY,
            "backup names a different repository",
        )
        _, epoch_key, _ = _readback(
            artifact,
            manifest=args.manifest,
            receipt_key=args.receipt_key,
            key_path=key,
        )
        with GovernedWorkflowStore.open(args.store, args.repository) as store:
            result = retire_restore_stage(
                store,
                args.space,
                key=args.key,
                archive_key=args.archive_key,
                epoch_key=epoch_key,
                encrypted_manifest=artifact.encrypted_manifest,
                read=artifact.read,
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
