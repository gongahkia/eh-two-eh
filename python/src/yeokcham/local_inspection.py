"""Read immutable local facts for the command line."""

import os
import sqlite3
from typing import TYPE_CHECKING

from . import _attachment_linux as native
from .attached_observation import observe_attached
from .attachment_reader import AttachmentEvidence, RecordedPhase
from .content import Entry, Verifier
from .copy_out_recovery_store import CopyOutRecoveryReader
from .detached_store import SpaceState
from .errors import Code, ContentError
from .identities import CaptureId, SnapshotId, WorkspaceId
from .managed_capture import ManagedCaptureReader, _managed, status_fields
from .managed_rebind import ManagedRebindReader, _capture_binding
from .object_files import StoreError
from .observation import ObservationRefused, Resolver, native_path
from .private_store import MAX_SEQUENCE, Capture
from .reference_workflow_store import ReferenceWorkflowReader
from .restore_operation_store import _lookup_operation
from .save_reference import _references

if TYPE_CHECKING:
    from .cli_context import InspectionView

Fields = dict[str, object]


def _claim_path(attachment: AttachmentEvidence) -> str:
    claim = attachment.claim
    return os.fsdecode(native_path((*claim.parent.components, claim.leaf)))


def list_spaces(
    reader: CopyOutRecoveryReader,
    after: WorkspaceId | None,
    limit: int,
    *,
    recorded_paths: bool = False,
) -> Fields:
    if not 1 <= limit <= 1000:
        raise ValueError("Space page requires a limit of 1..1000")
    metadata = reader._metadata
    with metadata._reader(), metadata._connection() as db:
        rows = db.execute(
            "SELECT id,cursor FROM space WHERE id>? ORDER BY id LIMIT ?",
            (b"" if after is None else after.raw, limit + 1),
        ).fetchall()
        page: list[Fields] = []
        for raw, cursor in rows[:limit]:
            identity = WorkspaceId(raw)
            entry: Fields = {"space": identity.hex(), "cursor": cursor}
            if recorded_paths:
                attachment = metadata._claim_evidence(db, identity)
                if isinstance(reader, ManagedRebindReader):
                    attachment = _capture_binding(db, attachment)
                entry["recorded_path"] = (
                    None if attachment is None else _claim_path(attachment)
                )
            page.append(entry)
    return {
        "spaces": page,
        "next_after": page[-1]["space"] if len(rows) > limit else None,
    }


def space_status(
    reader: CopyOutRecoveryReader,
    space: WorkspaceId,
    *,
    detailed: bool = False,
    live: bool = False,
    view: "InspectionView | None" = None,
) -> Fields:
    metadata = reader._metadata
    with metadata._reader():
        with metadata._connection() if view is None else view() as db:
            result, state, cursor, attachment = _recorded_status(
                reader, db, space, detailed=detailed, live=live
            )
        if live and cursor is not None and result["restore"] is None:
            try:
                observed = _working_comparison(reader, state, cursor, attachment)
            except StoreError as error:
                if error.code not in ("RecoveryRequired", "Stale"):
                    raise
                result["working_reason"] = str(error)
            else:
                result["working_state"] = (
                    "clean" if observed["matches_save"] else "modified"
                )
    return result


def _recorded_status(
    reader: CopyOutRecoveryReader,
    db: sqlite3.Connection,
    space: WorkspaceId,
    *,
    detailed: bool,
    live: bool,
) -> tuple[Fields, SpaceState, Capture | None, AttachmentEvidence | None]:
    metadata = reader._metadata
    db.execute("BEGIN")
    state = metadata._state(db, space)
    cursor = None if state.cursor is None else metadata._capture(db, state.cursor)
    attachment = metadata._claim_evidence(db, space)
    rebound = (
        _capture_binding(db, attachment)
        if isinstance(reader, ManagedRebindReader) and (detailed or live)
        else attachment
    )
    owner = db.execute(
        """SELECT a.operation,p.key FROM restore_active_owner a
           JOIN restore_operation o ON o.id=a.operation
           JOIN restore_plan_intent p ON p.id=o.intent WHERE a.space=?""",
        (space.raw,),
    ).fetchone()
    active = None if owner is None else _lookup_operation(metadata, db, space, owner[1])
    if owner is not None and (active is None or active.identity.raw != owner[0]):
        raise StoreError(
            "InvalidStore", "active restore identity differs from its intent"
        )
    managed = (
        _managed(metadata, db, space)
        if isinstance(reader, ManagedCaptureReader)
        else None
    )
    attachment = rebound if detailed else attachment
    placement = native.Placement.NO_CLAIM
    path = None
    if attachment is not None:
        claim = attachment.claim
        path = _claim_path(attachment)
        placement = (
            native.Placement.NO_SEAL
            if attachment.seal is None
            else native.inspect(
                claim, attachment.seal, metadata._protected_directories()
            )
        )
    result: Fields = {
        "space": space.hex(),
        "cursor": None
        if cursor is None
        else {"save": cursor.identity.sequence, "state": cursor.snapshot.hex()},
        "version": state.version,
        "attachment": {
            "path": path,
            "phase": None if attachment is None else attachment.phase,
            "placement": placement,
        },
        "working_state": "unknown",
        "managed": None if managed is None else status_fields(managed),
        "restore": None
        if active is None
        else {
            "operation": active.identity.hex(),
            "key_hex": active.plan.key.hex(),
            "phase": active.progress.phase,
            "serial": active.progress.serial,
            "action": active.progress.action,
            "reason": active.progress.reason,
            "target_save": active.plan.intent.target.sequence,
        },
    }
    if detailed:
        result["working_check"] = "live" if live else "recorded"
        result["pending_saves"] = db.execute(
            """SELECT count(*) FROM save_request
               WHERE space=? AND state='pending' AND expected_version=?""",
            (space.raw, state.version),
        ).fetchone()[0]
        result["accepted"] = None
        if isinstance(reader, ReferenceWorkflowReader):
            try:
                accepted = reader._peer_status(db, space)
            except ContentError as error:
                if error.code is not Code.UNAVAILABLE:
                    raise
            else:
                result["accepted"] = {
                    "record": accepted.current.record.hex(),
                    "state": accepted.current.state.hex(),
                    "heads": [head.hex() for head in accepted.heads],
                }
                if accepted.checkout_basis is not None:
                    result["checkout_base"] = accepted.checkout_basis.record.hex()
    return result, state, cursor, rebound


def save_history(
    reader: CopyOutRecoveryReader,
    space: WorkspaceId,
    after: int,
    limit: int,
    *,
    detailed: bool,
    view: "InspectionView | None" = None,
) -> Fields:
    metadata = reader._metadata
    metadata._history_bounds(after, limit)
    with (
        metadata._reader(),
        metadata._connection() if view is None else view() as db,
    ):
        state = metadata._state(db, space)
        history: Fields = {
            "space": space.hex(),
            "cursor": None if state.cursor is None else state.cursor.sequence,
            "saves": [
                {
                    "save": item.identity.sequence,
                    "parent": None if item.parent is None else item.parent.sequence,
                    "state": item.snapshot.hex(),
                }
                for item in metadata._history(db, space, after, limit)
            ],
        }
        if detailed and state.cursor is not None:
            saved, base = _references(metadata, db, state.cursor)
            history["reference"] = str(saved)
            history["base"] = None if base is None else str(base)
    return history


def verify_history(
    reader: CopyOutRecoveryReader, space: WorkspaceId, after: int, limit: int
) -> Fields:
    """Verify every retained State in a bounded Save page under the publication gate."""
    if not -1 <= after < MAX_SEQUENCE or not 1 <= limit <= 100:
        raise ValueError("history verification page requires a limit of 1..100")
    metadata = reader._metadata
    with metadata._reader():
        with metadata._connection() as db:
            state = metadata._state(db, space)
            rows = db.execute(
                """SELECT seq,snapshot FROM save WHERE space=? AND seq>?
                   ORDER BY seq LIMIT ?""",
                (space.raw, after, limit + 1),
            ).fetchall()
        page = rows[:limit]
        for raw in dict.fromkeys(raw for _, raw in page):
            metadata._verify(SnapshotId(raw))
    return {
        "space": space.hex(),
        "version": state.version,
        "verified": [
            {"save": sequence, "state": SnapshotId(raw).hex()} for sequence, raw in page
        ],
        "next_after": page[-1][0] if len(rows) > limit else None,
    }


def _entry(entry: Entry | None) -> Fields | None:
    if entry is None:
        return None
    return {
        "kind": entry.kind,
        "mode": None if entry.mode is None else entry.mode.name.lower(),
        "content": None if entry.content is None else entry.content.hex(),
    }


def _text(verifier: Verifier, entry: Entry | None) -> list[str] | None:
    if entry is None:
        return []
    if entry.kind != "file" or entry.content is None:
        return None
    data = verifier.content(entry.content, max_bytes=16 * 1024).data
    if data is None:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if any(
        not character.isprintable() and character not in "\n\t" for character in text
    ):
        return None
    lines = text.splitlines(keepends=True)
    return lines if len(lines) <= 400 else None


def compare_saves(
    reader: CopyOutRecoveryReader,
    before: CaptureId,
    after: CaptureId,
    limit: int,
    after_path: tuple[bytes, ...],
    *,
    patches: bool = False,
) -> Fields:
    if not 1 <= limit <= 1000:
        raise ValueError("diff page requires a limit of 1..1000")
    metadata = reader._metadata
    with metadata._reader():
        with metadata._connection() as db:
            left = metadata._capture(db, before)
            right = metadata._capture(db, after)
        verifier = Verifier(metadata._files.read_frame, _canonical_manifests=set())
        with metadata._closure_errors():
            old = verifier.snapshot(left.snapshot, max_file_bytes=0)
            new = (
                old
                if left.snapshot == right.snapshot
                else verifier.snapshot(right.snapshot, max_file_bytes=0)
            )
        page = _changes(old, new, verifier, verifier, limit, after_path, patches)
    return {
        "from": {
            "space": before.workspace.hex(),
            "save": before.sequence,
            "state": left.snapshot.hex(),
        },
        "to": {
            "space": after.workspace.hex(),
            "save": after.sequence,
            "state": right.snapshot.hex(),
        },
        **page,
    }


def compare_observed_states(
    reader: CopyOutRecoveryReader,
    before: SnapshotId,
    after: SnapshotId,
    resolve: Resolver | None,
    limit: int,
    after_path: tuple[bytes, ...],
) -> Fields:
    if not 1 <= limit <= 1000:
        raise ValueError("diff page requires a limit of 1..1000")
    with reader._metadata._reader():
        left = Verifier(reader._metadata._files.read_frame)
        right = left if resolve is None else Verifier(resolve)
        return _changes(
            left.snapshot_structure(before),
            right.snapshot_structure(after),
            left,
            right,
            limit,
            after_path,
            True,
        )


def _changes(
    old: dict[tuple[bytes, ...], Entry],
    new: dict[tuple[bytes, ...], Entry],
    left: Verifier,
    right: Verifier,
    limit: int,
    after_path: tuple[bytes, ...],
    patches: bool,
) -> Fields:
    from difflib import unified_diff

    changes: list[Fields] = []
    more = False
    remaining = 1024 * 1024
    for path in sorted(old.keys() | new.keys()):
        if path <= after_path:
            continue
        previous, current = _entry(old.get(path)), _entry(new.get(path))
        if previous == current:
            continue
        if len(changes) == limit:
            more = True
            break
        change: Fields = {
            "path": os.fsdecode(b"/".join(path)),
            "path_hex": b"/".join(path).hex(),
            "change": "added"
            if previous is None
            else "removed"
            if current is None
            else "modified",
            "before": previous,
            "after": current,
        }
        if patches and remaining > 0:
            before_lines = _text(left, old.get(path))
            after_lines = _text(right, new.get(path))
            patch = (
                None
                if before_lines is None or after_lines is None
                else list(unified_diff(before_lines, after_lines))[2:]
            )
            size = (
                0 if patch is None else sum(len(line.encode("utf-8")) for line in patch)
            )
            if size <= remaining:
                change["patch"] = patch
            remaining -= size
        changes.append(change)
    return {
        "changes": changes,
        "next_after_path_hex": changes[-1]["path_hex"] if more else None,
    }


def _working_position(
    reader: ManagedCaptureReader, db: sqlite3.Connection, space: WorkspaceId
) -> SpaceState:
    db.execute("BEGIN")
    if db.execute(
        "SELECT 1 FROM restore_active_owner WHERE space=?", (space.raw,)
    ).fetchone():
        raise StoreError("RecoveryRequired", "a restore owns this Space")
    return reader._metadata._state(db, space)


def _working_comparison(
    reader: CopyOutRecoveryReader,
    state: SpaceState,
    saved: Capture,
    attachment: AttachmentEvidence | None,
    *,
    limit: int = 0,
    after_path: tuple[bytes, ...] = (),
) -> Fields:
    """Compare files under the caller's publication lease, then read fresh metadata."""
    if not isinstance(reader, ManagedCaptureReader):
        raise StoreError("RecoveryRequired", "working comparison needs a managed Space")
    metadata = reader._metadata
    space = state.workspace
    if (
        attachment is None
        or attachment.phase is not RecordedPhase.ACTIVATION
        or attachment.seal is None
    ):
        raise StoreError(
            "RecoveryRequired", "working comparison needs an active attachment"
        )
    with observe_attached(
        attachment.claim,
        attachment.seal,
        limits=metadata._capture_export_limits,
        protected=metadata._protected_directories(),
        use_ignore_rules=True,
        _verify_detached=bool(limit),
        _retain_frames=bool(limit),
    ) as observed:
        if isinstance(observed, ObservationRefused):
            raise StoreError("RecoveryRequired", observed.describe())
        same = saved.snapshot == observed.snapshot
        result: Fields = {"matches_save": same}
        if limit:
            result.update(
                {
                    "from": {
                        "space": space.hex(),
                        "save": saved.identity.sequence,
                        "state": saved.snapshot.hex(),
                    },
                    "to": {
                        "space": space.hex(),
                        "working": True,
                        "state": observed.snapshot.hex(),
                    },
                    "changes": [],
                    "next_after_path_hex": None,
                }
            )
            if not same:
                result.update(
                    compare_observed_states(
                        reader,
                        saved.snapshot,
                        observed.snapshot,
                        observed.resolve,
                        limit,
                        after_path,
                    )
                )
    with metadata._connection() as db:
        current = _working_position(reader, db, space)
        if current != state or _comparison_attachment(reader, db, space) != attachment:
            raise StoreError(
                "Stale", "the current Save or attachment changed during inspection"
            )
    return result


def _comparison_attachment(
    reader: ManagedCaptureReader, db: sqlite3.Connection, space: WorkspaceId
) -> AttachmentEvidence | None:
    evidence = reader._metadata._claim_evidence(db, space)
    return (
        _capture_binding(db, evidence)
        if isinstance(reader, ManagedRebindReader)
        else evidence
    )


def compare_working(
    reader: CopyOutRecoveryReader,
    space: WorkspaceId,
    limit: int,
    after_path: tuple[bytes, ...],
    *,
    view: "InspectionView | None" = None,
) -> Fields:
    if not 1 <= limit <= 1000:
        raise ValueError("diff page requires a limit of 1..1000")
    if not isinstance(reader, ManagedCaptureReader):
        raise StoreError("RecoveryRequired", "working comparison needs a managed Space")
    metadata = reader._metadata
    with metadata._reader():
        with metadata._connection() if view is None else view() as db:
            state = _working_position(reader, db, space)
            if state.cursor is None:
                raise StoreError("RecoveryRequired", "this Space has no current Save")
            saved = metadata._capture(db, state.cursor)
            attachment = _comparison_attachment(reader, db, space)
        return _working_comparison(
            reader, state, saved, attachment, limit=limit, after_path=after_path
        )


def diff_cursor(raw: str) -> tuple[bytes, ...]:
    try:
        path = tuple(bytes.fromhex(raw).split(b"/"))
    except ValueError as error:
        raise ContentError(Code.INVALID_CONTENT, "invalid diff cursor hex") from error
    if any(part in (b"", b".", b"..") or b"\0" in part for part in path):
        raise ContentError(Code.INVALID_CONTENT, "invalid diff cursor path")
    return path
