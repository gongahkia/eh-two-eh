"""Local Store capacity, explicit reclamation and backup rotation."""

import argparse
import os
import sqlite3
from itertools import islice
from pathlib import Path

from . import archive_lifecycle, archive_range
from .archive_artifact import ArchiveArtifact
from .archive_coverage import ArchiveCatalog, CiphertextId
from .archive_image import archive_image
from .archive_receipt import verify_completed_history_coverage
from .detached_reclaim import plan_reclamation, reclaim_objects
from .errors import Code, ContentError, require
from .governed_workflow_store import GovernedWorkflowReader, GovernedWorkflowStore
from .identities import StoredObjectId
from .object_files import StoreError
from .private_store import _errors


def configure(parser: argparse.ArgumentParser) -> None:
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--scan",
        action="store_true",
        help="verify retained roots and list exact unrooted object IDs",
    )
    mode.add_argument(
        "--quarantine",
        nargs="+",
        type=StoredObjectId.from_hex,
        metavar="OBJECT",
        help="quarantine the exact unrooted object IDs after rechecking roots",
    )
    mode.add_argument(
        "--purge-quarantined",
        nargs="+",
        type=StoredObjectId.from_hex,
        metavar="OBJECT",
        help="permanently remove the exact quarantined object IDs after rechecking roots",
    )
    parser.add_argument(
        "--destination",
        type=Path,
        metavar="DIRECTORY",
        help="also show free bytes on this backup destination filesystem",
    )
    parser.add_argument("--limit", type=int, default=20, help="show 1 to 100 entries")
    parser.add_argument(
        "--before",
        type=int,
        metavar="GENERATION",
        help="list backup requests older than this generation",
    )
    parser.add_argument(
        "--after-object",
        type=StoredObjectId.from_hex,
        metavar="OBJECT",
        help="list object IDs after this one in the scan",
    )
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS)


def _free_bytes(filesystem: os.statvfs_result) -> int:
    return filesystem.f_bavail * filesystem.f_frsize


def _backup_rows(
    db: sqlite3.Connection, *, before: int | None, limit: int
) -> list[dict[str, object]]:
    dependencies, retirements = archive_lifecycle.relations(db)
    rows = db.execute(
        f"""SELECT r.generation,r.key,r.saves,u.manifest,c.generation,
                   d.generation,d.base,t.replacement,
                   (SELECT count(*) FROM {dependencies} x
                        LEFT JOIN {retirements} tx ON tx.generation=x.generation
                        WHERE x.base=u.manifest AND tx.generation IS NULL)
              FROM archive_request r
              LEFT JOIN archive_upload u USING(generation)
              LEFT JOIN archive_receipt c USING(generation)
              LEFT JOIN {dependencies} d USING(generation)
              LEFT JOIN {retirements} t USING(generation)
             WHERE ? IS NULL OR r.generation < ?
             ORDER BY r.generation DESC LIMIT ?""",
        (before, before, limit),
    )
    result = []
    for (
        generation,
        key,
        saves,
        manifest,
        verified,
        dependency,
        base,
        replacement,
        dependents,
    ) in rows:
        row: dict[str, object] = {
            "generation": generation,
            "key_hex": key.hex(),
            "saves": saves,
            "manifest": None if manifest is None else manifest.hex(),
            "state": (
                "Retired"
                if replacement is not None
                else "Verified"
                if verified is not None
                else "UploadRecorded"
                if manifest is not None
                else "Prepared"
            ),
            "dependency_known": dependency is not None,
            "base_manifest": None if base is None else base.hex(),
            "depending_requests": dependents,
            "replacement_generation": replacement,
        }
        if replacement is not None:
            replacements = archive_lifecycle.replacements_for(
                db, generation, replacement
            )
            if len(replacements) > 1:
                row["replacement_generations"] = list(replacements)
        result.append(row)
    return result


def _objects(
    identities: tuple[StoredObjectId, ...], after: StoredObjectId | None, limit: int
) -> dict[str, object]:
    start = b"" if after is None else after.raw
    page = list(
        islice(
            (identity.hex() for identity in identities if identity.raw > start),
            limit + 1,
        )
    )
    return {
        "ids": page[:limit],
        "next_after": page[limit - 1] if len(page) > limit else None,
    }


def inspect(args: argparse.Namespace) -> dict[str, object]:
    selected = args.quarantine or args.purge_quarantined
    if selected:
        return _reclaim(args, tuple(selected))
    if not 1 <= args.limit <= 100 or (
        args.before is not None and not 0 <= args.before < 2**63
    ):
        raise ValueError(
            "storage report needs a limit of 1–100 and a nonnegative generation"
        )
    if args.after_object is not None and not args.scan:
        raise ValueError("--after-object requires --scan")
    with GovernedWorkflowReader.open(args.store, args.repository) as reader:
        metadata = reader._metadata
        with metadata._reader(), metadata._connection() as db:
            db.execute("BEGIN")
            saves, uncovered = db.execute(
                f"""SELECT count(*), coalesce(sum(NOT EXISTS(
                       SELECT 1 FROM archive_save_pin p
                         JOIN {archive_lifecycle.active_receipts(db)} r USING(generation)
                        WHERE (p.space,p.seq,p.snapshot)=(s.space,s.seq,s.snapshot)
                   )),0) FROM save s"""
            ).fetchone()
            spaces, pending, restores, staged, unfinished_backups = db.execute(
                """SELECT
                       (SELECT count(*) FROM space),
                       (SELECT count(*) FROM save_request WHERE state='pending'),
                       (SELECT count(*) FROM restore_active_owner),
                       (SELECT count(*) FROM restore_staged s JOIN restore_operation_event e
                           ON e.operation=s.operation
                          AND e.serial=(SELECT max(last.serial) FROM restore_operation_event last
                                        WHERE last.operation=s.operation)
                          WHERE e.phase NOT IN ('completed','cancelled')),
                       (SELECT count(*) FROM archive_request r LEFT JOIN archive_receipt c
                        USING(generation) WHERE c.generation IS NULL)"""
            ).fetchone()
            rows = _backup_rows(db, before=args.before, limit=args.limit + 1)
        result: dict[str, object] = {
            "status": "StorageReport",
            "available_bytes": _free_bytes(os.fstatvfs(metadata._files.root)),
            "spaces": spaces,
            "retained_saves": saves,
            "saves_without_active_receipt": uncovered,
            "pending_saves": pending,
            "active_restores": restores,
            "unfinished_staged_restores": staged,
            "unfinished_backups": unfinished_backups,
            "backup_requests": rows[: args.limit],
            "next_before": rows[args.limit - 1]["generation"]
            if len(rows) > args.limit
            else None,
            "object_scan": None,
        }
        if args.destination is not None:
            destination = args.destination.resolve()
            result["destination"] = str(destination)
            try:
                result["destination_available_bytes"] = _free_bytes(
                    os.statvfs(destination)
                )
            except FileNotFoundError:
                result["destination_available_bytes"] = None
        if args.scan:
            try:
                plan = plan_reclamation(metadata)
            except (ContentError, StoreError) as error:
                result["scan_blocked"] = str(error)
            else:
                result["object_scan"] = {
                    "unreachable": {
                        **_objects(plan.unreachable, args.after_object, args.limit),
                        "count": len(plan.unreachable),
                        "logical_bytes": plan.unreachable_bytes,
                    },
                    "quarantined": {
                        **_objects(plan.quarantined, args.after_object, args.limit),
                        "count": len(plan.quarantined),
                        "logical_bytes": plan.quarantined_bytes,
                    },
                }
        return result


def _reclaim(
    args: argparse.Namespace, selected: tuple[StoredObjectId, ...]
) -> dict[str, object]:
    purge = args.purge_quarantined is not None
    with GovernedWorkflowStore.open(args.store, args.repository) as store:
        metadata = store._metadata
        changed = reclaim_objects(metadata, selected, purge=purge)
        return {
            "status": "StorageCleanup",
            "action": "purge" if purge else "quarantine",
            "selected": len(selected),
            "objects": [identity.hex() for identity in changed],
            "available_bytes": _free_bytes(os.fstatvfs(metadata._files.root)),
        }


def track_archive(
    args: argparse.Namespace,
    artifact: ArchiveArtifact,
    catalog: ArchiveCatalog,
) -> dict[str, object]:
    completion = artifact.completion
    require(
        completion.scope.repository == args.repository,
        Code.INTEGRITY,
        "Backup names a different repository.",
    )
    with GovernedWorkflowStore.open(args.store, args.repository) as store:
        metadata = store._metadata
        base = catalog.base_manifest
        with metadata._reader(), metadata._transaction("archive-track") as db:
            _require_local_receipt(db, artifact, args.receipt_key)
            recorded = archive_lifecycle.remember_dependency(
                db, completion.generation, None if base is None else base.raw
            )
    return {
        "status": "ArchiveTracked",
        "manifest": completion.manifest.hex(),
        "base_manifest": None if base is None else base.hex(),
        "recorded": recorded,
    }


def retire_archive(
    args: argparse.Namespace,
    candidates: list[tuple[ArchiveArtifact, ArchiveCatalog, bytes]],
) -> dict[str, object]:
    candidates.sort(key=lambda candidate: candidate[0].completion.generation)
    ranges = all(
        catalog.version == archive_range.CATALOG_VERSION for _, catalog, _ in candidates
    )
    for artifact, catalog, _ in candidates:
        require(
            catalog.base_manifest is None
            and (ranges or (len(candidates) == 1 and catalog.version == 3)),
            Code.INVALID_CONTENT,
            "Supply a full segmented replacement or standalone Save ranges. "
            "Create replacements without --base.",
        )
        require(
            artifact.completion.scope.repository == args.repository,
            Code.INTEGRITY,
            "Backup names a different repository.",
        )

    retired: CiphertextId = args.retire_manifest
    replacements = tuple(
        artifact.completion.generation for artifact, _, _ in candidates
    )
    with GovernedWorkflowStore.open(args.store, args.repository) as store:
        metadata = store._metadata
        with metadata._reader(), metadata._connection() as db:
            db.execute("BEGIN")
            for artifact, _, _ in candidates:
                _require_local_receipt(db, artifact, args.receipt_key)
            old = db.execute(
                """SELECT generation,r.key FROM archive_upload u
                     JOIN archive_receipt c USING(generation)
                     JOIN archive_request r USING(generation) WHERE u.manifest=?""",
                (retired.raw,),
            ).fetchall()
            if len(old) != 1:
                raise ContentError(
                    Code.UNAVAILABLE, "No unique verified archive to retire."
                )
            generation, old_key = old[0]
            selection = (int(generation), retired.raw, replacements)
            needed = archive_lifecycle.check_retirement(db, *selection)
        changed = False
        if needed:
            if ranges:
                _require_save_only(store, old_key)
            for artifact, catalog, epoch_key in candidates:
                verify_completed_history_coverage(
                    expected_completion=artifact.completion,
                    trusted_receipt_key=args.receipt_key,
                    signature=artifact.signature,
                    key=epoch_key,
                    expected=catalog.history,
                    encrypted_manifest=artifact.encrypted_manifest,
                    read=artifact.read,
                )
            with (
                _errors(),
                metadata._files.locked("publication", exclusive=True),
                metadata._transaction("archive-retire") as db,
            ):
                for artifact, _, _ in candidates:
                    _require_local_receipt(db, artifact, args.receipt_key)
                changed = archive_lifecycle.retire(db, *selection)
    manifests = [artifact.completion.manifest.hex() for artifact, _, _ in candidates]
    return {
        "status": "ArchiveRetired",
        "manifest": retired.hex(),
        "replacement_manifest": manifests[0],
        **({"replacement_manifests": manifests} if len(manifests) > 1 else {}),
        "recorded": changed,
    }


def _require_save_only(store: GovernedWorkflowStore, key: bytes) -> None:
    # Inspect the frozen scope of the receipt being retired. Work performed
    # since it was issued cannot add recovery obligations to that receipt.
    image = store.read_archive_image(key)
    if archive_range.is_range(image):
        return
    with archive_image(image, store._metadata.repository) as (db, _):
        outside_saves = db.execute(
            """SELECT
               EXISTS(SELECT 1 FROM workflow_authority)
               OR EXISTS(SELECT 1 FROM workflow_basis)
               OR EXISTS(SELECT 1 FROM workflow_candidate)
               OR EXISTS(SELECT 1 FROM workflow_outbox)
               OR EXISTS(SELECT 1 FROM restore_draft)
               OR EXISTS(SELECT 1 FROM restore_plan_intent)
               OR EXISTS(SELECT 1 FROM restore_operation)
               OR EXISTS(SELECT 1 FROM copy_out_plan)
               OR EXISTS(SELECT 1 FROM save_request WHERE state='pending')
               OR EXISTS(
                   SELECT snapshot FROM root
                   UNION SELECT state FROM attachment_claim
                   UNION SELECT snapshot FROM archive_save_pin
                   EXCEPT SELECT snapshot FROM save
               )"""
        ).fetchone()[0]
    require(
        not outside_saves,
        Code.UNAVAILABLE,
        "Save ranges cannot replace this archive's shared history, operation data "
        "or other recovery roots outside completed Saves. Keep a full archive.",
    )


def _require_local_receipt(
    db: sqlite3.Connection, artifact: ArchiveArtifact, receipt_key: bytes
) -> None:
    completion = artifact.completion
    row = db.execute(
        """SELECT r.account,r.epoch,r.receipt_key,u.manifest,c.signature
             FROM archive_request r JOIN archive_upload u USING(generation)
             JOIN archive_receipt c USING(generation) WHERE r.generation=?""",
        (completion.generation,),
    ).fetchone()
    require(
        row
        == (
            completion.scope.account.raw,
            completion.scope.epoch.raw,
            receipt_key,
            completion.manifest.raw,
            artifact.signature,
        ),
        Code.UNAVAILABLE,
        "The pinned archive needs its original verified receipt in this Store.",
    )
