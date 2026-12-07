"""Local Yeokcham V2 command line for the qualified native store profile."""

import argparse
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

from . import cli_context, cli_output
from .attached_observation import observe_attached
from .attachment_control import AttachmentToken
from .attachment_reader import RecordedPhase
from .attachment_writer import AttachmentReceipt
from .authority_bundle import EpochId
from .copy_out_applying_store import PausedCopyOut
from .copy_out_cleanup_store import DeferredCopyOutCleanup
from .copy_out_completed_store import PausedCopyOutCompletion, PausedCopyOutResult
from .copy_out_materialized_store import PausedCopyOutMaterialization
from .copy_out_plan import CopyOutPlanId
from .copy_out_recovery_store import (
    CopyOutRecoveryId,
    CopyOutRecoveryReader,
    CopyOutRecoveryStore,
    RecoveredCopyOut,
)
from .detached_store import SpaceState
from .errors import Code, ContentError
from .governed_workflow_store import GovernedWorkflowReader
from .identities import (
    CaptureId,
    RecordId,
    RepositoryId,
    SnapshotId,
    StoredObjectId,
    WorkspaceId,
)
from .ignore_inspection import explain_ignore, ignore_path
from .local_inspection import (
    compare_observed_states,
    compare_saves,
    compare_working,
    diff_cursor,
    list_spaces,
    save_history,
    space_status,
    verify_history,
)
from .managed_capture import ManagedCaptureStore, status_fields
from .managed_rebind import (
    ManagedRebindReader,
    ManagedRebindStore,
    RebindPlanId,
    managed_store_types,
)
from .object_files import StoreError
from .observation import ObservationRefused
from .private_store import CaptureResult
from .reference_workflow_store import ReferenceWorkflowStore
from .restore_apply_control import RestoreConfirmation, decode_action
from .restore_operation_progress import OperationAction, OperationPhase
from .restore_operation_store import RestoreOperation, _at_serial, _lookup_operation
from .restore_plan_intent import UpdateChoices
from .restore_prepared_store import RestorePreviewStale
from .restore_recovery_control import RecoveryConfirmation, RecoveryIntentId
from .restore_staged_plan import StagedPlanId
from .save_discovery import label_name, labels, path_history, save_label
from .save_reference import SaveReference, references, verify_reference
from .terminal import Terminal

JsonLine = dict[str, object]

_APFS_COMMANDS = frozenset(
    {
        "doctor",
        "init",
        "status",
        "save",
        "history",
        "history-verify",
        "diff",
        "restore",
        "restore-plan",
        "restore-status",
        "restore-resume",
        "restore-cancel",
        "restore-recovery-plan",
        "restore-recover",
    }
)


def _save_argument(value: str) -> int | SaveReference:
    return SaveReference.parse(value) if value.startswith("yc2:") else int(value)


def _parser(
    *, explicit: bool, json_errors: bool, expanded: bool, selected: str | None = None
) -> argparse.ArgumentParser:
    class Parser(cli_output.Parser):
        pass

    Parser.json_errors = json_errors
    parser = Parser(prog="yeokcham-v2", allow_abbrev=False)
    if explicit:
        parser.add_argument(
            "--profile",
            choices=(
                "local",
                "managed",
                "managed-rebind",
                "managed-rebind-restore",
                "reference-workflow",
                "reviewed-workflow",
                "governed-workflow",
            ),
            default="local",
        )
        parser.add_argument("--store", required=True, type=Path)
        parser.add_argument("--repository", required=True, type=RepositoryId.from_hex)
    else:
        parser.description = "Save privately. Compare, restore, and share exact work."
        parser.set_defaults(profile=cli_context.PROFILE)
        parser.epilog = (
            "Run from a managed directory or one of its children. For explicit "
            "stores, use yeokcham-v2 --store PATH --repository ID COMMAND."
        )
        parser.add_argument(
            "--help-all",
            action="help",
            help="show service, workflow and recovery commands",
        )
    parser.add_argument("--json", action="store_true", help="emit versioned JSON")
    commands = parser.add_subparsers(
        dest="command",
        required=True,
        metavar="COMMAND",
        parser_class=Parser,
    )

    def command(
        name: str, help_text: str, *, key: bool = False, auto_key: bool = False
    ) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument(
            "space" if explicit else "--space",
            type=WorkspaceId.from_hex,
            help="exact Space ID"
            if explicit
            else "select an exact Space in this repository",
        )
        if key:
            options = sub.add_mutually_exclusive_group(
                required=explicit or not auto_key
            )
            options.add_argument("--key", type=os.fsencode)
            options.add_argument("--key-hex", dest="key", type=bytes.fromhex)
        return sub

    def read_commands(selected: str | None = None) -> None:
        if selected in (None, "history"):
            history = command("history", "list retained Saves")
            history.add_argument("--after", default=-1, type=int)
            history.add_argument("--limit", default=100, type=int)
            history.add_argument(
                "--path",
                type=lambda value: ignore_path(os.fsencode(value)),
                help="find changes to a project-relative path, newest first",
            )
            history.add_argument(
                "--before", type=int, help="continue a path search before this Save"
            )
        if selected is None and not explicit:
            label = command(
                "label", "name an exact private Save or find private labels"
            )
            label.add_argument("name", type=label_name, nargs="?", metavar="NAME")
            label.add_argument("save", type=_save_argument, nargs="?", metavar="SAVE")
            label.add_argument(
                "--after", type=label_name, help="list labels after this name"
            )
            label.add_argument(
                "--limit", type=int, default=100, help="maximum labels to list"
            )
        if selected in (None, "history-verify"):
            verify = command(
                "history-verify", "verify the object closure of retained Saves"
            )
            verify.add_argument("--after", default=-1, type=int)
            verify.add_argument("--limit", default=10, type=int)
        if selected in (None, "space-list"):
            spaces = commands.add_parser("space-list", help="discover local Spaces")
            spaces.add_argument("--after", type=WorkspaceId.from_hex)
            spaces.add_argument("--limit", default=100, type=int)
        if selected in (None, "status"):
            status = command(
                "status", "show working changes, the current Save and recovery"
            )
            if not explicit:
                status.add_argument(
                    "--recorded",
                    action="store_true",
                    help="skip the live filesystem scan",
                )
        if selected in (None, "diff"):
            diff = command("diff", "compare working files or two retained Saves")
            if explicit:
                diff.add_argument("--from-save", required=True, type=int)
                diff.add_argument("--to-save", required=True, type=int)
            else:
                diff.add_argument(
                    "from_save", type=_save_argument, nargs="?", metavar="SAVE"
                )
                diff.add_argument(
                    "to_save", type=_save_argument, nargs="?", metavar="TO_SAVE"
                )
                diff.epilog = "With no arguments compare working files with their current Save. With one exact yc2 reference, compare it with its starting point."
            diff.add_argument("--to-space", type=WorkspaceId.from_hex)
            diff.add_argument("--limit", default=1000, type=int)
            diff.add_argument("--after-path-hex", default=(), type=diff_cursor)

    def subcommand_json() -> None:
        for sub in dict.fromkeys(commands.choices.values()):
            sub.add_argument(
                "--json",
                action="store_true",
                default=argparse.SUPPRESS,
                help="emit versioned JSON",
            )

    if selected is not None:
        read_commands(selected)
        subcommand_json()
        return parser

    from . import cli_backup, cli_private, reference_workflow_cli
    from .transfer_progress import progress_argument

    init = commands.add_parser(
        "init",
        help="initialize a fresh V2 store"
        if explicit
        else "Save and manage an existing directory",
    )
    if not explicit:
        init.add_argument("directory", type=Path, nargs="?", default=Path("."))
        doctor = commands.add_parser(
            "doctor",
            help="check runtime and workspace paths without installing a Store",
        )
        doctor.add_argument("directory", type=Path, nargs="?", default=Path("."))

    if explicit:
        attach = command(
            "attach", "register a Space and attach a working directory", key=True
        )
        attach.add_argument("--parent", required=True, type=Path)
        attach.add_argument("--staging", required=True, type=Path)
        attach.add_argument("--leaf", required=True, type=os.fsencode)
        attach.add_argument("--token", required=True, type=AttachmentToken.from_hex)
        source = attach.add_mutually_exclusive_group()
        source.add_argument(
            "--record",
            type=RecordId.from_hex,
            help="seed a new managed directory from an accepted record",
        )
        source.add_argument(
            "--adopt",
            action="store_true",
            help="save and attach the existing directory in place",
        )
    else:
        attach = commands.add_parser(
            "attach", help="continue an exact Save in a new Space"
        )
        attach.add_argument("directory", type=Path)
        attach.add_argument(
            "--from",
            dest="source",
            required=True,
            type=SaveReference.parse,
            metavar="REFERENCE",
        )
        options = attach.add_mutually_exclusive_group()
        options.add_argument("--key", type=os.fsencode)
        options.add_argument("--key-hex", dest="key", type=bytes.fromhex)
        attach.add_argument(
            "--progress", action="store_true", help="show checkout progress on stderr"
        )
        checkout = commands.add_parser(
            "checkout", help="open a locally verified accepted record in a new checkout"
        )
        checkout.add_argument("record", type=RecordId.from_hex, metavar="RECORD")
        checkout.add_argument("directory", type=Path, metavar="DIRECTORY")
        clone = commands.add_parser(
            "clone", help="open a signed invitation in a new checkout"
        )
        clone.add_argument("source", metavar="SOURCE")
        clone.add_argument("directory", type=Path)
        reference_workflow_cli.trust_arguments(clone)
        clone.add_argument("--repository-id", type=RepositoryId.from_hex)
        clone.add_argument("--root", type=bytes.fromhex)
        clone.add_argument("--epoch", type=EpochId.from_hex)
        clone.add_argument("--record", type=RecordId.from_hex)
        clone.add_argument("--policy", type=RecordId.from_hex)
        clone.add_argument("--ca-file", type=Path)
        progress_argument(clone)
        options = clone.add_mutually_exclusive_group()
        options.add_argument("--key", type=os.fsencode)
        options.add_argument("--key-hex", dest="key", type=bytes.fromhex)
        auto = commands.add_parser(
            "auto-saves", help="enable, disable or check automatic Saves at login"
        )
        auto.add_argument("action", choices=("enable", "disable", "status"))
        backup = commands.add_parser(
            "backup", help="protect or recover private history"
        )
        cli_backup.configure(backup)
        private = commands.add_parser(
            "private", help="exchange an exact private Save between your devices"
        )
        cli_private.configure(private)
    command("save", "save the attached working directory", key=True, auto_key=True)
    read_commands()

    preview = command(
        "restore-plan",
        "retain the working State and preview an exact restore",
        key=True,
    )
    preview.add_argument("--save", required=True, type=int)
    preview.add_argument(
        "--path",
        dest="restore_paths",
        action="append",
        default=[],
        metavar="FILE",
        help="select a Space-relative file or symlink (repeat to select multiple paths)",
    )
    restore = command(
        "restore",
        "preview or confirm an exact restore"
        if not explicit
        else "confirm and apply an exact restore plan",
        key=True,
        auto_key=True,
    )
    if not explicit:
        restore.description = (
            "Give a Save number to preview the file changes and retain the working "
            "State. Working files change only when you run the printed confirmation."
        )
        restore.add_argument("save", metavar="SAVE", nargs="?", type=int)
        restore.add_argument(
            "--path",
            dest="restore_paths",
            action="append",
            default=[],
            metavar="FILE",
            help="select a Space-relative file or symlink (repeat to select multiple paths)",
        )
    restore.add_argument("--confirm", required=explicit, type=StagedPlanId.from_hex)
    if not explicit:
        update = command(
            "update",
            "preview or apply an exact accepted record in this checkout",
            key=True,
            auto_key=True,
        )
        update.add_argument(
            "record",
            metavar="RECORD",
            nargs="?",
            type=RecordId.from_hex,
            help="exact accepted record from a verified invitation or catch-up",
        )
        update.add_argument("--confirm", type=StagedPlanId.from_hex, metavar="PLAN")
        update.add_argument(
            "--carry",
            action="store_true",
            help="preview keeping compatible private edits in place",
        )
        for flag, label in (
            ("--keep-team", "use the incoming team's version of a conflicting file"),
            ("--take-private", "use the working copy of a conflicting file"),
        ):
            update.add_argument(
                flag, action="append", default=[], metavar="PATH", help=label
            )
    command("restore-status", "inspect a restore by its original key", key=True)

    draft = command(
        "restore-recovery-plan",
        "preview Recovery from a recorded restore pause",
        key=True,
    )
    draft.add_argument("--serial", required=True, type=int)
    draft.add_argument(
        "--mode", choices=("keep-current", "restore-safety"), required=True
    )
    recover = command(
        "restore-recover",
        "confirm and finish an exact restore Recovery draft",
        key=True,
    )
    recover.add_argument("--serial", required=True, type=int)
    recover.add_argument("--confirm", required=True, type=RecoveryIntentId.from_hex)
    resume = command(
        "restore-resume",
        "recheck a paused restore and continue the same intent",
        key=True,
    )
    resume.add_argument("--serial", required=True, type=int)
    cancel = command(
        "restore-cancel", "cancel an exact unmoved Prepared restore", key=True
    )
    cancel.add_argument("--serial", required=True, type=int)

    copy_plan = command(
        "copy-out-plan",
        "plan an exact Save or accepted record at an absent destination",
        key=True,
    )
    copy_source = copy_plan.add_mutually_exclusive_group(required=True)
    copy_source.add_argument("--save", type=int)
    copy_source.add_argument(
        "--record",
        type=RecordId.from_hex,
        help="accepted record in a new detached Space",
    )
    copy_plan.add_argument("--destination", required=True, type=os.fsencode)
    command(
        "copy-out", "confirm, publish and complete a copy-out", key=True
    ).add_argument("--plan", required=True, type=CopyOutPlanId.from_hex)
    command("copy-out-status", "inspect a copy-out by its original key", key=True)
    for name, description in (
        ("copy-out-cleanup", "verify and clean up an owned locator after Done"),
        ("copy-out-recovery-plan", "preview Recovery from a recorded copy-out pause"),
        ("copy-out-recover", "confirm the exact copy-out Recovery preview"),
    ):
        sub = command(name, description, key=True)
        sub.add_argument("--plan", required=True, type=CopyOutPlanId.from_hex)
        if name == "copy-out-recovery-plan":
            sub.add_argument("--after", default=0, type=int)
            sub.add_argument("--destination", type=os.fsencode)
        elif name == "copy-out-recover":
            sub.add_argument(
                "--confirm", required=True, type=CopyOutRecoveryId.from_hex
            )
    command("managed-register", "register an attached Space for scheduled capture")
    command("managed-status", "inspect the last managed check and completed Save")
    command("managed-pause", "pause scheduled capture in this Space")
    command("managed-resume", "resume scheduled capture in this Space")
    explanation = command("ignore-explain", "show the managed rule that decides a path")
    explanation.add_argument("path", type=lambda name: ignore_path(os.fsencode(name)))
    explanation.add_argument("--directory-if-missing", action="store_true")
    command("rebind-enroll", "enroll the original managed Space binding")
    command("rebind-status", "inspect the active managed rebind and its placement")
    command("rebind-plan", "preview a successor managed attachment binding", key=True)
    rebind = command(
        "rebind-confirm", "confirm an exact managed rebind preview", key=True
    )
    rebind.add_argument("--confirm", required=True, type=RebindPlanId.from_hex)
    service = commands.add_parser(
        "service-run", help="run the managed capture supervisor"
    )
    service.add_argument(
        "--runtime-dir",
        type=Path,
        help="existing private directory for the supervisor lock (default: XDG_RUNTIME_DIR)",
    )
    service.add_argument(
        "--interval",
        type=float,
        default=60,
        help="seconds between periodic full checks (default: 60)",
    )
    service.add_argument(
        "--once", action="store_true", help="perform one reconciliation per Space"
    )
    service.add_argument(
        "--include-store",
        nargs=2,
        action="append",
        default=[],
        metavar=("STORE", "REPOSITORY"),
    )
    reference_workflow_cli.configure(commands, explicit=explicit)
    if not explicit:
        carry = commands.add_parser(
            "carry", help="bring selected private file edits into a newer checkout"
        )
        carry.add_argument("source", type=SaveReference.parse, metavar="SOURCE_SAVE")
        carry.add_argument(
            "--onto",
            required=True,
            type=SaveReference.parse,
            metavar="TARGET_REFERENCE",
            help="exact yc2 Save reference printed by checkout, clone or history",
        )
        carry.add_argument(
            "--base",
            type=SaveReference.parse,
            metavar="ORIGINAL_SAVE",
            help="original version before the private edits (defaults to the source's starting Save)",
        )
        carry.add_argument(
            "paths",
            nargs="+",
            metavar="PATH",
            help="exact repository-relative files, including deletions",
        )
        carry.add_argument(
            "--keep-current",
            action="append",
            default=[],
            metavar="PATH",
            help="keep the target's version of a conflicting file",
        )
        carry.add_argument(
            "--take-private",
            action="append",
            default=[],
            metavar="PATH",
            help="take the source's version of a conflicting file",
        )
        carry.add_argument(
            "--to",
            type=Path,
            metavar="DIRECTORY",
            help="create a separate checkout below an existing private parent",
        )
        carry.add_argument(
            "--confirm",
            type=SnapshotId.from_hex,
            metavar="STATE",
            help="exact result printed by the preview; required with --to",
        )
        carry.add_argument(
            "--limit", default=1000, type=int, help="changes per preview page"
        )
        carry.add_argument(
            "--after-path-hex",
            default=(),
            type=diff_cursor,
            help="resume a preview at its exact next-page cursor",
        )
    subcommand_json()
    if not explicit and not expanded:
        visible = {
            "init",
            "doctor",
            "save",
            "status",
            "history",
            "diff",
            "restore",
            "update",
            "restore-status",
            "attach",
            "carry",
            "space-list",
            "label",
            "checkout",
            "clone",
            "backup",
            "private",
            "service-run",
            "auto-saves",
            "team",
            "inbox",
            "catch-up",
            "reconcile",
            "invite",
            "share",
            "publish",
            "receive",
            "preview",
            "review",
            "accept",
        }
        commands._choices_actions[:] = (
            action for action in commands._choices_actions if action.dest in visible
        )
    return parser


def _capture_state(reader: CopyOutRecoveryReader, target: CaptureId) -> SnapshotId:
    records = reader.history(target.workspace, after=target.sequence - 1, limit=1)
    if not records or records[0].identity != target:
        raise ContentError(Code.UNAVAILABLE, "missing exact Save")
    return records[0].snapshot


def _saved(result: CaptureResult) -> JsonLine:
    return {
        "status": "Saved" if result.changed else "Unchanged",
        "save": result.capture.sequence,
        "state": result.snapshot.hex(),
    }


def _save(
    store: CopyOutRecoveryStore,
    reader: CopyOutRecoveryReader,
    space: WorkspaceId,
    key: bytes,
) -> JsonLine:
    prior = reader.inspect_request(space, key)
    expected = reader.workspace(space)
    if prior is not None:
        if prior.result is not None:
            expected = SpaceState(space, prior.expected_version, prior.parent, None)
        if prior.result is not None or prior.closure == "verified":
            return _saved(
                store.append_capture(
                    space, prior.snapshot, lambda _: None, expected=expected, key=key
                )
            )

    attachment = reader.inspect_claim(space)
    if (
        attachment is None
        or attachment.phase is not RecordedPhase.ACTIVATION
        or attachment.seal is None
    ):
        raise StoreError("RecoveryRequired", "Save needs an active attachment")
    with observe_attached(
        attachment.claim,
        attachment.seal,
        protected=store._metadata._protected_directories(),
    ) as observed:
        if isinstance(observed, ObservationRefused):
            raise StoreError("RecoveryRequired", f"{observed.code}: {observed.detail}")
        return _saved(
            store.append_capture(
                space, observed.snapshot, observed.resolve, expected=expected, key=key
            )
        )


def _restore_plan(
    store: CopyOutRecoveryStore,
    reader: CopyOutRecoveryReader,
    space: WorkspaceId,
    key: bytes,
    target: CaptureId | None,
    *,
    paths: tuple[tuple[bytes, ...], ...] = (),
    detailed: bool = False,
    record: RecordId | None = None,
    carry: UpdateChoices | None = None,
) -> JsonLine:
    prior = reader.inspect_plan(space, key)
    if prior is None:
        attachment = reader.inspect_claim(space)
        if (
            attachment is None
            or attachment.phase is not RecordedPhase.ACTIVATION
            or attachment.seal is None
        ):
            raise StoreError("RecoveryRequired", "restore needs an active attachment")
        expected = reader.workspace(space)
        if target is None:
            if expected.cursor is None:
                raise ContentError(
                    Code.UNAVAILABLE, "Update requires a current private Save."
                )
            target = expected.cursor
        prior = store.record_plan(
            expected=expected,
            attachment=AttachmentReceipt(
                attachment.claim.identity, attachment.seal.identity
            ),
            target=target,
            target_state=_capture_state(reader, target),
            key=key,
            paths=paths,
            accepted=record,
            carry_choices=carry,
        )
    elif (
        (
            record is None
            and (prior.intent.target, prior.paths) != (target, tuple(sorted(paths)))
        )
        or (None if prior.intent.accepted is None else prior.intent.accepted[0])
        != record
        or prior.carry_choices != carry
    ):
        raise StoreError(
            "RequestMismatch",
            "original key targets a different Save, path selection or accepted record",
        )
    operation = store.start_operation(space, key=key)
    checkpoint = hashlib.sha256(b"yeokcham-v2/restore-checkpoint\0" + key).digest()
    staged = reader.inspect_staged(space, key)
    if staged is None:
        if carry is None:
            store.retain_state(
                space,
                key=key,
                capture_key=checkpoint,
                expected_serial=operation.progress.serial,
            )
        else:
            from .checkout_update import UpdateConflicts

            try:
                store.retain_state(
                    space,
                    key=key,
                    capture_key=checkpoint,
                    expected_serial=operation.progress.serial,
                )
            except UpdateConflicts as conflicts:
                assert record is not None
                return {
                    "status": "ChoiceRequired",
                    "target_record": record.hex(),
                    "team_changes": _path_names(conflicts.team),
                    "private_changes": _path_names(conflicts.private),
                    "conflicts": _path_names(conflicts.conflicts),
                }
        staged = store.stage_restore(
            space,
            key=key,
            capture_key=checkpoint,
            expected_serial=operation.progress.serial,
        )
    result: JsonLine = {
        "status": "Preview",
        "operation": operation.identity.hex(),
        "confirm": staged.identity.hex(),
        "target": prior.intent.target.sequence,
        "actions": [
            {
                "path": os.fsdecode(b"/".join(action.path)),
                "kind": action.kind.name.lower(),
            }
            for ordinal in range(len(staged.actions))
            for action in (decode_action(staged, operation.identity, ordinal),)
        ],
    }
    if paths:
        result["paths"] = [os.fsdecode(b"/".join(path)) for path in sorted(paths)]
    if detailed:
        retained = reader.inspect_retention(space, key, staged.capture_key)
        if retained is None:
            raise StoreError(
                "InvalidStore", "staged restore is missing its retained State"
            )
        result.update(
            {
                "key_hex": key.hex(),
                "retained_working_state": retained.working.hex(),
                "target_state": retained.target.hex()
                if carry is not None
                else prior.intent.materialization_state.hex(),
            }
        )
        if paths:
            result["result_state"] = retained.target.hex()
        if carry is not None:
            from . import content
            from .checkout_update import changed_paths

            assert prior.intent.carry is not None
            with reader._metadata._reader():
                verifier = content.Verifier(reader._metadata._files.read_frame)
                base, team, merged = map(
                    verifier.snapshot_structure,
                    (
                        prior.intent.carry[0],
                        prior.intent.materialization_state,
                        retained.target,
                    ),
                )
            result.update(
                {
                    "carried": True,
                    "team_changes": _path_names(changed_paths(base, team)),
                    "private_changes": _path_names(changed_paths(team, merged)),
                    "comparison": compare_observed_states(
                        reader, retained.working, retained.target, None, 50, ()
                    ),
                }
            )
    if record is not None:
        result["target_record"] = record.hex()
    return result


def _path_names(paths: tuple[tuple[bytes, ...], ...]) -> list[str]:
    return [os.fsdecode(b"/".join(path)) for path in paths]


def _restore_status(
    reader: CopyOutRecoveryReader, operation: RestoreOperation
) -> JsonLine:
    progress = operation.progress
    label = {
        OperationPhase.COMPLETED: "Done",
        OperationPhase.COMMITTED: "Switched",
    }.get(progress.phase, progress.phase.value)
    intent = operation.plan.intent
    status: JsonLine = {
        "status": label,
        "operation": operation.identity.hex(),
        "serial": progress.serial,
        "reason": progress.reason,
        "action": progress.action,
        "key_hex": operation.plan.key.hex(),
        "target_save": intent.target.sequence,
        "target_state": intent.materialization_state.hex(),
        "source_save": intent.source.sequence,
        "source_state": intent.source_state.hex(),
    }
    if intent.accepted is not None:
        status["target_record"] = intent.accepted[0].hex()
        if progress.action is OperationAction.COMPLETE:
            completed = reader.inspect_completed(intent.workspace, operation.plan.key)
            if (
                completed is None
                or completed.receipt is None
                or completed.receipt.updated_save is None
            ):
                raise StoreError(
                    "InvalidStore", "completed update lacks its private Save"
                )
            status["updated_save"] = completed.receipt.updated_save.sequence
        elif progress.phase is OperationPhase.COMPLETED:
            status["update_recovered"] = True
    if operation.plan.paths:
        status["paths"] = [
            os.fsdecode(b"/".join(path)) for path in operation.plan.paths
        ]
    staged = reader.inspect_staged(intent.workspace, operation.plan.key)
    if staged is not None:
        retained = reader.inspect_retention(
            intent.workspace, operation.plan.key, staged.capture_key
        )
        if retained is None:
            raise StoreError(
                "InvalidStore", "staged restore is missing its retained State"
            )
        status["plan"] = staged.identity.hex()
        status["retained_working_state"] = retained.working.hex()
        if intent.carry is not None:
            status["target_state"] = retained.target.hex()
        if operation.plan.paths:
            status["result_state"] = retained.target.hex()
    return status


def _restore(
    store: CopyOutRecoveryStore,
    reader: CopyOutRecoveryReader,
    space: WorkspaceId,
    key: bytes,
    confirm: StagedPlanId,
    *,
    update: bool = False,
) -> JsonLine:
    intent = reader.inspect_plan(space, key)
    if intent is not None and (intent.intent.accepted is not None) != update:
        command = "restore" if update else "update"
        raise StoreError("RequestMismatch", f"Confirm this plan with {command}.")
    staged = reader.inspect_staged(space, key)
    if staged is None or staged.identity != confirm:
        raise StoreError("RequestMismatch", "restore requires its exact staged plan")
    prior = reader.inspect_operation(space, key) if update else None
    prepared = store.prepare_restore(
        space, key=key, expected_serial=staged.serial, plan=confirm
    )
    store.begin_applying(
        space,
        key=key,
        expected_serial=prepared.operation.progress.serial,
        confirmation=RestoreConfirmation(
            prepared.operation.identity, confirm, staged.nonce
        ),
    )
    result = _drive_restore(store, reader, space, key, generation=0)
    if update and "updated_save" in result:
        result["replayed"] = (
            prior is not None and prior.progress.action is OperationAction.COMPLETE
        )
    return result


def _operation_generation(
    reader: CopyOutRecoveryReader,
    space: WorkspaceId,
    key: bytes,
    serial: int | None = None,
) -> tuple[RestoreOperation, int]:
    metadata = reader._metadata
    with metadata._reader(), metadata._connection() as db:
        operation = _lookup_operation(metadata, db, space, key)
        if operation is None:
            raise ContentError(Code.UNAVAILABLE, "missing restore operation")
        if serial is not None:
            if not 0 <= serial <= operation.progress.serial:
                raise StoreError("Stale", "requested restore serial does not exist")
            operation = _at_serial(db, operation, serial)
        generation = db.execute(
            """SELECT coalesce(max(generation),0) FROM restore_recovery_generation
               WHERE operation=? AND serial<=?""",
            (operation.identity.raw, operation.progress.serial),
        ).fetchone()[0]
    return operation, int(generation)


def _drive_restore(
    store: CopyOutRecoveryStore,
    reader: CopyOutRecoveryReader,
    space: WorkspaceId,
    key: bytes,
    *,
    generation: int,
) -> JsonLine:
    while True:
        operation, current_generation = _operation_generation(reader, space, key)
        if current_generation != generation:
            raise StoreError(
                "Stale", "restore is owned by a different Recovery generation"
            )
        progress = operation.progress
        serial = progress.serial
        if progress.phase is OperationPhase.APPLYING:
            inspection = reader.inspect_application(space, key)
            if inspection is None or inspection.operation != operation:
                continue
            if inspection.acknowledged < inspection.total:
                store.apply_next(space, key=key, expected_serial=serial)
            else:
                store.materialize_restore(space, key=key, expected_serial=serial)
        elif progress.phase is OperationPhase.RECOVERY:
            if progress.action is OperationAction.RECOVER_SAFETY:
                store.publish_safety_stage(space, key=key, expected_serial=serial)
            elif progress.action in (
                OperationAction.RECOVERY_SAFETY_READY,
                OperationAction.RECOVERY_SAFETY_ACK,
                OperationAction.RECOVERY_SAFETY_RESUME,
            ):
                applied = store.apply_next(space, key=key, expected_serial=serial)
                if applied.pair is None and applied.operation == operation:
                    store.materialize_restore(space, key=key, expected_serial=serial)
            else:
                store.materialize_restore(space, key=key, expected_serial=serial)
        elif progress.phase is OperationPhase.MATERIALIZED:
            store.commit_restore(space, key=key, expected_serial=serial)
        elif progress.phase is OperationPhase.COMMITTED:
            store.complete_restore(space, key=key, expected_serial=serial)
        else:
            return _restore_status(reader, operation)


def _prepare_restore_recovery(
    store: CopyOutRecoveryStore,
    space: WorkspaceId,
    key: bytes,
    serial: int,
    mode: str,
) -> JsonLine:
    draft = (
        store.prepare_recovery(space, key=key, expected_serial=serial)
        if mode == "keep-current"
        else store.prepare_restore_safety(space, key=key, expected_serial=serial).draft
    )
    intent = draft.intent
    return {
        "status": "Recovery preview",
        "mode": mode,
        "operation": intent.operation.hex(),
        "key_hex": key.hex(),
        "serial": intent.paused_serial,
        "generation": intent.generation,
        "confirm": intent.identity.hex(),
        "observed_state": draft.observed_state.hex(),
        "result_state": intent.result.hex(),
        "safety_state": intent.safety.hex(),
        "affected": [os.fsdecode(b"/".join(path)) for path in intent.affected],
    }


def _recover_restore(
    store: CopyOutRecoveryStore,
    reader: CopyOutRecoveryReader,
    space: WorkspaceId,
    key: bytes,
    serial: int,
    identity: RecoveryIntentId,
) -> JsonLine:
    draft = reader.inspect_recovery_intent(space, key, serial)
    if draft is None or draft.intent.identity != identity:
        raise StoreError(
            "RequestMismatch", "restore requires its exact Recovery preview"
        )
    intent = draft.intent
    store.begin_recovery(
        space,
        key=key,
        expected_serial=serial,
        confirmation=RecoveryConfirmation(
            intent.operation, intent.generation, identity, intent.nonce
        ),
    )
    return _drive_restore(store, reader, space, key, generation=intent.generation)


def _resume_restore(
    store: CopyOutRecoveryStore,
    reader: CopyOutRecoveryReader,
    space: WorkspaceId,
    key: bytes,
    serial: int,
) -> JsonLine:
    pause, generation = _operation_generation(reader, space, key, serial)
    action = pause.progress.action
    if action is OperationAction.APPLY_PAUSE:
        resume = store.resume_applying
    elif action is OperationAction.RECOVERY_SAFETY_PAUSE:
        resume = store.resume_safety_action
    elif action is OperationAction.RECOVERY_MATERIALIZE_PAUSE:
        resume = store.resume_keep_current
    elif action in (
        OperationAction.MATERIALIZE_PAUSE,
        OperationAction.RECOVERY_SAFETY_MATERIALIZE_PAUSE,
    ):
        resume = store.resume_materialization
    elif action in (
        OperationAction.COMMIT_PAUSE,
        OperationAction.RECOVERY_COMMIT_PAUSE,
        OperationAction.RECOVERY_SAFETY_COMMIT_PAUSE,
    ):
        resume = store.resume_commit
    elif action in (
        OperationAction.COMPLETE_PAUSE,
        OperationAction.RECOVERY_COMPLETE_PAUSE,
        OperationAction.RECOVERY_SAFETY_COMPLETE_PAUSE,
    ):
        resume = store.resume_completion
    else:
        raise StoreError(
            "RecoveryRequired", "this pause needs an explicit restore Recovery plan"
        )
    resume(space, key=key, expected_serial=serial)
    return _drive_restore(store, reader, space, key, generation=generation)


def _copy_out(
    store: CopyOutRecoveryStore,
    reader: CopyOutRecoveryReader,
    space: WorkspaceId,
    key: bytes,
    plan: CopyOutPlanId,
) -> JsonLine:
    if reader.inspect_copy_out_stage(space, key) is None:
        store.stage_copy_out(space, key=key, plan=plan)
    store.prepare_copy_out(space, key=key, plan=plan)
    store.begin_copy_out(space, key=key, plan=plan)
    store.publish_copy_out(space, key=key, plan=plan)
    store.materialize_copy_out(space, key=key, plan=plan)
    store.commit_copy_out(space, key=key, plan=plan)
    store.complete_copy_out(space, key=key, plan=plan)
    return _cleanup(store, reader, space, key, plan)


def _cleanup(
    store: CopyOutRecoveryStore,
    reader: CopyOutRecoveryReader,
    space: WorkspaceId,
    key: bytes,
    plan: CopyOutPlanId,
) -> JsonLine:
    cleanup = store.clean_copy_out(space, key=key, plan=plan)
    result = cleanup.completed.result
    recovered = reader.inspect_copy_out_recovery(space, key)
    destination = (
        recovered.intent.placement.destination
        if isinstance(recovered, RecoveredCopyOut)
        else result.destination
    )
    return {
        "status": "Done",
        "save": result.target.sequence,
        "destination": os.fsdecode(destination),
        "cleanup": "deferred"
        if isinstance(cleanup, DeferredCopyOutCleanup)
        else "complete",
        "cleanup_reason": cleanup.reason
        if isinstance(cleanup, DeferredCopyOutCleanup)
        else None,
    }


def _copy_status(
    reader: CopyOutRecoveryReader, space: WorkspaceId, key: bytes
) -> JsonLine:
    recorded = reader.inspect_copy_out_plan(space, key)
    if recorded is None:
        raise ContentError(Code.UNAVAILABLE, "copy-out Plan not found for original key")
    recovery = reader.inspect_copy_out_recovery(space, key)
    placement = (
        recovery.intent.placement
        if isinstance(recovery, RecoveredCopyOut)
        else recorded.plan
    )
    status: JsonLine = {
        "plan": recorded.identity.hex(),
        "save": recorded.plan.target.sequence,
        "destination": os.fsdecode(placement.destination),
    }
    for label, inspector in (
        ("Done", reader.inspect_copy_out_completed),
        ("Committed", reader.inspect_copy_out_result),
        ("Materialized", reader.inspect_copy_out_materialized),
        ("Published", reader.inspect_copy_out_publication),
        ("Applying", reader.inspect_copy_out_applying),
        ("Prepared", reader.inspect_copy_out_prepared),
    ):
        receipt = inspector(space, key)
        if receipt is not None:
            if isinstance(
                receipt,
                (
                    PausedCopyOut,
                    PausedCopyOutMaterialization,
                    PausedCopyOutResult,
                    PausedCopyOutCompletion,
                ),
            ):
                status["status"] = "Paused"
                status["phase"] = label
            else:
                status["status"] = label
                if label == "Done":
                    status["cleanup"] = (
                        "complete"
                        if reader.inspect_copy_out_cleanup(space, key)
                        else "pending"
                    )
            return status
    status["status"] = "Planned"
    return status


def _read(
    reader: CopyOutRecoveryReader,
    args: argparse.Namespace,
    *,
    view: cli_context.InspectionView | None = None,
) -> JsonLine:
    if args.command == "space-list":
        return list_spaces(
            reader, args.after, args.limit, recorded_paths=args.human_output
        )
    space = args.space
    if args.command == "status":
        return space_status(
            reader,
            space,
            detailed=args.detailed,
            live=getattr(args, "recorded", True) is False,
            view=view,
        )
    if args.command == "diff":
        if args.from_save is None:
            if args.to_space is not None:
                raise ValueError("--to-space requires a retained Save comparison")
            return compare_working(
                reader, space, args.limit, args.after_path_hex, view=view
            )
        before, after = _diff_saves(reader, args)
        return compare_saves(
            reader,
            before,
            after,
            args.limit,
            args.after_path_hex,
            patches=args.detailed,
        )
    if args.command == "history-verify":
        return verify_history(reader, space, args.after, args.limit)
    if args.command == "history":
        if args.path is not None:
            if args.after != -1:
                raise ValueError("use --before to page through path history")
            return path_history(reader, space, args.path, args.before, args.limit)
        if args.before is not None:
            raise ValueError("--before requires --path")
        return save_history(
            reader, space, args.after, args.limit, detailed=args.detailed, view=view
        )
    if args.command == "label":
        if args.name is None:
            return labels(reader, args.store, after=args.after, limit=args.limit)
        if args.after is not None or args.limit != 100:
            raise ValueError("label paging requires listing all labels")
        source = args.save
        if type(source) is int:
            capture = CaptureId(space, source)
            source = SaveReference(
                args.repository, capture, _capture_state(reader, capture)
            )
        if source is not None and source.capture.workspace != space:
            raise ValueError(
                "exact Save belongs to another Space. Use its checkout or pass --space."
            )
        return save_label(reader, args.store, args.name, source)
    if args.command == "restore-status":
        operation = reader.inspect_operation(space, args.key)
        if operation is None:
            raise ContentError(Code.UNAVAILABLE, "missing restore operation")
        return _restore_status(reader, operation)
    return _copy_status(reader, space, args.key)


def _reference_fields(reader: CopyOutRecoveryReader, capture: CaptureId) -> JsonLine:
    saved, base = references(reader, capture)
    return {"reference": str(saved), "base": None if base is None else str(base)}


def _diff_saves(
    reader: CopyOutRecoveryReader, args: argparse.Namespace
) -> tuple[CaptureId, CaptureId]:
    first, second = args.from_save, args.to_save
    if isinstance(first, SaveReference):
        verify_reference(reader, first)
        if second is None:
            _, base = references(reader, first.capture)
            if base is None:
                raise ContentError(
                    Code.UNAVAILABLE, "this Save has no earlier starting point"
                )
            return base.capture, first.capture
        before = first.capture
    else:
        if second is None:
            raise ValueError("provide two Save numbers or one exact yc2 reference")
        before = CaptureId(args.space, first)
    if isinstance(second, SaveReference):
        verify_reference(reader, second)
        return before, second.capture
    return before, CaptureId(args.to_space or args.space, second)


def _write(
    store: CopyOutRecoveryStore, reader: CopyOutRecoveryReader, args: argparse.Namespace
) -> JsonLine:
    space, key = args.space, args.key
    match args.command:
        case "attach":
            if args.adopt:
                if (
                    not isinstance(store, ReferenceWorkflowStore)
                    or not store._supports_peer_history()
                ):
                    raise ContentError(
                        Code.UNSUPPORTED, "adoption requires a peer workflow profile"
                    )
                store.register_workspace(space)
                receipt = store.adopt(
                    space,
                    parent=args.parent,
                    staging=args.staging,
                    leaf=args.leaf,
                    key=key,
                    token=args.token,
                )
            elif args.record is None:
                store.register_workspace(space)
                receipt = store.attach(
                    space,
                    parent=args.parent,
                    staging=args.staging,
                    leaf=args.leaf,
                    key=key,
                    token=args.token,
                )
            else:
                if not isinstance(store, ReferenceWorkflowStore):
                    raise ValueError(
                        "accepted-record attachment requires a peer workflow profile"
                    )
                receipt = store.attach_checkout(
                    space,
                    args.record,
                    parent=args.parent,
                    staging=args.staging,
                    leaf=args.leaf,
                    key=key,
                    token=args.token,
                )
            return {
                "status": "Attached",
                "claim": receipt.claim.hex(),
                "seal": receipt.seal.hex(),
            }
        case "save":
            if isinstance(store, ManagedCaptureStore):
                result = _saved(store.save_attached(space, key))
            else:
                result = _save(store, reader, space, key)
            if args.detailed:
                sequence = result["save"]
                assert type(sequence) is int
                result.update(_reference_fields(reader, CaptureId(space, sequence)))
            return result
        case "restore-plan":
            return _restore_plan(
                store,
                reader,
                space,
                key,
                CaptureId(space, args.save),
                paths=tuple(
                    ignore_path(os.fsencode(path)) for path in args.restore_paths
                ),
                detailed=args.detailed,
            )
        case "restore":
            return _restore(store, reader, space, key, args.confirm)
        case "update-plan":
            return _restore_plan(
                store,
                reader,
                space,
                key,
                None,
                record=args.record,
                detailed=args.detailed,
                carry=tuple(
                    sorted(
                        (ignore_path(os.fsencode(path)), private)
                        for values, private in (
                            (args.keep_team, False),
                            (args.take_private, True),
                        )
                        for path in values
                    )
                )
                if args.carry
                else None,
            )
        case "update":
            return _restore(store, reader, space, key, args.confirm, update=True)
        case "restore-recovery-plan":
            return _prepare_restore_recovery(store, space, key, args.serial, args.mode)
        case "restore-recover":
            return _recover_restore(
                store, reader, space, key, args.serial, args.confirm
            )
        case "restore-resume":
            return _resume_restore(store, reader, space, key, args.serial)
        case "restore-cancel":
            cancelled = store.cancel_restore(
                space, key=key, expected_serial=args.serial
            )
            return _restore_status(reader, cancelled.operation)
        case "copy-out-plan":
            if args.record is None:
                target = CaptureId(space, args.save)
                state = _capture_state(reader, target)
            else:
                if not isinstance(store, ReferenceWorkflowStore):
                    raise ValueError(
                        "accepted-record copy-out requires the reference-workflow profile"
                    )
                checkout = store.capture_checkout(space, args.record)
                target, state = checkout.capture, checkout.snapshot
            plan = store.plan_copy_out(
                target,
                target_state=state,
                destination=args.destination,
                key=key,
            )
            return {
                "status": "Planned",
                "plan": plan.identity.hex(),
                "destination": os.fsdecode(plan.plan.destination),
            }
        case "copy-out":
            return _copy_out(store, reader, space, key, args.plan)
        case "copy-out-cleanup":
            return _cleanup(store, reader, space, key, args.plan)
        case "copy-out-recovery-plan":
            draft = store.prepare_copy_out_recovery(
                space,
                key=key,
                plan=args.plan,
                after=args.after,
                destination=args.destination,
            )
            return {
                "status": "Recovery preview",
                "confirm": draft.identity.hex(),
                "generation": draft.generation,
                "phase": draft.phase,
                "mode": draft.mode,
                "destination": os.fsdecode(draft.placement.destination),
            }
        case "copy-out-recover":
            recovered = store.recover_copy_out(
                space, key=key, plan=args.plan, intent=args.confirm
            )
            return {
                "status": "Done",
                "save": recovered.completed.result.target.sequence,
                "destination": os.fsdecode(recovered.intent.placement.destination),
                "generation": recovered.intent.generation,
            }
        case _:
            raise ValueError(f"unknown command {args.command}")


def _managed_command(args: argparse.Namespace) -> JsonLine:
    writer_type, reader_type = managed_store_types(args.profile)
    if args.command == "managed-status":
        with reader_type.open(args.store, args.repository) as reader:
            status = reader.inspect_managed(args.space)
        if status is None:
            raise ContentError(
                Code.UNAVAILABLE, "Space is not registered for managed capture"
            )
        return status_fields(status)
    with writer_type.open(args.store, args.repository) as store:
        if args.command == "managed-register":
            status = store.register_managed(args.space)
        else:
            status = store.pause_managed(args.space, args.command == "managed-pause")
    return status_fields(status)


def _rebind_command(args: argparse.Namespace) -> JsonLine:
    if args.profile in ("local", "managed"):
        raise ValueError("rebind requires a managed rebind profile")
    writer_type, reader_type = managed_store_types(args.profile)
    assert issubclass(writer_type, ManagedRebindStore)
    assert issubclass(reader_type, ManagedRebindReader)
    if args.command == "rebind-status":
        with reader_type.open(args.store, args.repository) as reader:
            state = reader.inspect_rebind(args.space)
        return {
            "enrolled": state.enrolled,
            "generation": 0 if state.active is None else state.active.generation,
            "confirm": None if state.active is None else state.active.identity.hex(),
            "placement": state.placement,
        }
    with writer_type.open(args.store, args.repository) as writer:
        if args.command == "rebind-enroll":
            return {
                "status": "Enrolled",
                "seal": writer.enroll_rebind(args.space).hex(),
            }
        if args.command == "rebind-plan":
            plan = writer.plan_rebind(args.space, args.key)
            status = "Rebind preview"
        else:
            plan = writer.confirm_rebind(args.space, args.key, args.confirm)
            status = "Rebound"
    return {
        "status": status,
        "confirm": plan.identity.hex(),
        "generation": plan.generation,
    }


def _ignore_explain(args: argparse.Namespace) -> JsonLine:
    _, reader_type = managed_store_types(args.profile)
    with reader_type.open(args.store, args.repository) as reader:
        attachment = reader.inspect_capture_attachment(args.space)
        explanation = explain_ignore(
            attachment,
            args.path,
            reader._metadata._protected_directories(),
            directory_if_missing=args.directory_if_missing,
        )
        # Refuse a concurrently superseded capture binding.
        if reader.inspect_capture_attachment(args.space) != attachment:
            raise StoreError(
                "Stale", "managed attachment changed during ignore inspection"
            )
    return {
        "ignored": explanation.ignored,
        "matched_path_hex": None
        if explanation.matched_path is None
        else b"/".join(explanation.matched_path).hex(),
        "rule_path": None
        if explanation.source is None
        else os.fsdecode(b"/".join(explanation.source)),
        "rule_line": explanation.line,
    }


def _service(args: argparse.Namespace) -> int:
    import signal
    from threading import Event

    from .managed_service import ManagedRepository, supervise

    configured = os.environ.get("XDG_RUNTIME_DIR")
    runtime = args.runtime_dir
    if runtime is None:
        if not configured:
            raise ValueError("service needs XDG_RUNTIME_DIR or --runtime-dir")
        runtime = Path(configured)
    repositories = (
        ManagedRepository(args.store, args.repository, args.profile),
        *(
            ManagedRepository(Path(path), RepositoryId.from_hex(repo), args.profile)
            for path, repo in args.include_store
        ),
    )
    stop = Event()

    def stop_service(_number: int, _frame: object) -> None:
        stop.set()

    by_path = {
        str(repository.path): repository.identity.hex() for repository in repositories
    }

    def report(result: JsonLine) -> None:
        if args.json:
            space = result.get("space")
            print(
                json.dumps(
                    cli_output.envelope(
                        "service-run",
                        result,
                        repository=by_path.get(str(result.get("store"))),
                        space=space if isinstance(space, str) else None,
                        outcome="blocked"
                        if result.get("status") == "Blocked"
                        else "ok",
                    )
                ),
                flush=True,
            )
        else:
            print(json.dumps(result), flush=True)

    previous = {
        event: signal.signal(event, stop_service)
        for event in (signal.SIGTERM, signal.SIGINT)
    }
    try:
        healthy = supervise(
            repositories,
            runtime,
            stop,
            report,
            interval=args.interval,
            once=args.once,
        )
    finally:
        for event, handler in previous.items():
            signal.signal(event, handler)
    return 0 if healthy else 1


def _parse(argv: list[str], versioned: bool, explicit: bool) -> argparse.Namespace:
    expanded = "--help-all" in argv
    leading = next((token for token in argv if token != "--json"), None)
    selected = None
    if (
        not explicit
        and not expanded
        and leading
        in (
            "status",
            "history",
            "history-verify",
            "space-list",
            "diff",
        )
    ):
        selected = leading
    parser = _parser(
        explicit=explicit, json_errors=versioned, expanded=expanded, selected=selected
    )
    args = parser.parse_args(argv)
    args.requested_command = args.command
    args.command = {
        "invite": "workflow-offer",
        "receive": "workflow-receive",
        "review": "workflow-review",
        "accept": "workflow-accept",
        "preview": "workflow-status",
        "reconcile": "workflow-status",
    }.get(args.command, args.command)
    args.detailed = args.json or not explicit
    args.human_output = not (explicit or args.json)
    if args.command == "catch-up":
        action = (args.record, args.author, args.signer_socket)
        if any(value is not None for value in action) and any(
            value is None for value in action
        ):
            parser.error(
                "catch-up needs --record, --author and --signer-socket together"
            )
    if not explicit and args.command == "clone":
        pins = (args.repository_id, args.root, args.epoch, args.record, args.policy)
        if args.trust is not None:
            if any(value is not None for value in pins):
                parser.error("choose either --trust or all five individual pins")
            trust = args.trust
            args.repository_id, args.root, args.epoch, args.record, args.policy = (
                trust.repository,
                trust.root,
                trust.epoch,
                trust.record,
                trust.policy,
            )
        elif any(value is None for value in pins):
            parser.error(
                "clone requires --trust or all of --repository-id, --root, --epoch, --record and --policy"
            )
    if not explicit and args.command == "restore":
        if (args.save is None) == (args.confirm is None):
            parser.error("give an exact Save to preview or --confirm PLAN to apply")
        if args.confirm is not None and args.key is None:
            parser.error("--confirm requires the original --key or --key-hex")
        if args.confirm is not None and args.restore_paths:
            parser.error("--path requires a Save preview")
        if args.confirm is None:
            args.command = "restore-plan"
    if args.command == "update":
        if (args.record is None) == (args.confirm is None):
            parser.error(
                "give an accepted RECORD to preview or --confirm PLAN to apply"
            )
        if args.confirm is not None and args.key is None:
            parser.error("--confirm requires the original --key or --key-hex")
        if args.confirm is not None and (
            args.carry or args.keep_team or args.take_private
        ):
            parser.error(
                "carry choices are part of the preview, not confirmation arguments"
            )
        if (args.keep_team or args.take_private) and not args.carry:
            parser.error("file choices require an update --carry preview")
        if args.confirm is None:
            args.command = "update-plan"
    return args


def _reference_diff(args: argparse.Namespace) -> bool:
    return (
        args.command == "diff"
        and isinstance(args.from_save, SaveReference)
        and (args.to_save is None or isinstance(args.to_save, SaveReference))
    )


def _set_context(args: argparse.Namespace, context: cli_context.Context) -> None:
    args.store, args.repository, args.context_root = (
        context.store,
        context.repository,
        context.root,
    )
    if hasattr(args, "space") and args.space is None:
        args.space = context.space
    if hasattr(args, "key") and args.key is None:
        args.key = secrets.token_bytes(16)


def _bind_context(args: argparse.Namespace) -> None:
    if args.command == "publish":
        context = cli_context.for_publication(args.publication)
    elif _reference_diff(args):
        if args.space is not None or args.to_space is not None:
            raise ValueError("exact references already specify their Spaces")
        context = cli_context.for_save(args.from_save)
    else:
        context = cli_context.discover(
            Path.cwd(),
            allow_recovery=args.command == "service-run"
            or (args.command == "backup" and args.backup_mode == "storage")
            or args.command.startswith(
                (
                    "rebind-",
                    "restore-recovery-",
                    "restore-recover",
                    "restore-resume",
                    "restore-status",
                    "restore-cancel",
                )
            ),
        )
    _set_context(args, context)


def _carry(args: argparse.Namespace) -> JsonLine:
    from .private_carry import plan_carry

    if (args.to is None) != (args.confirm is None):
        raise ValueError(
            "use --to DIRECTORY and --confirm STATE together after previewing"
        )
    context = cli_context.for_save(args.source)
    args.repository, args.space = context.repository, context.space
    paths = tuple(tuple(os.fsencode(path).split(b"/")) for path in args.paths)
    choices = {}
    for values, take_private in ((args.keep_current, False), (args.take_private, True)):
        for item in values:
            path = tuple(os.fsencode(item).split(b"/"))
            if path in choices:
                raise ValueError("choose one side per conflicting file")
            choices[path] = take_private
    with GovernedWorkflowReader.open(context.store, context.repository) as reader:
        plan = plan_carry(reader, args.source, args.onto, args.base, paths, choices)
        result: JsonLine = {
            "base": str(plan.base),
            "source": str(args.source),
            "target": str(args.onto),
        }
        if plan.state is None:
            return {
                **result,
                "status": "Conflicted",
                "conflicts": [os.fsdecode(b"/".join(path)) for path in plan.conflicts],
            }
        if args.to is None:

            def resolve(identity: StoredObjectId) -> bytes | None:
                return plan.frames.get(identity) or reader._metadata._files.read_frame(
                    identity
                )

            return {
                **result,
                "status": "CarryPreview",
                "state": plan.state.hex(),
                "comparison": compare_observed_states(
                    reader,
                    args.onto.state,
                    plan.state,
                    resolve,
                    args.limit,
                    args.after_path_hex,
                ),
            }
    if args.confirm != plan.state:
        raise ValueError(
            "carry result differs from the preview; review the result again"
        )
    context, attached = cli_context.continue_save(
        args.to, args.onto, b"yeokcham/cli/carry/v1", carried=(plan.state, plan.frames)
    )
    args.space = context.space
    with GovernedWorkflowReader.open(context.store, context.repository) as reader:
        save = int(plan.state != args.onto.state)
        attached.update(_reference_fields(reader, CaptureId(context.space, save)))
    return attached


def main(argv: list[str] | None = None) -> int:
    tokens = sys.argv[1:] if argv is None else argv
    options = [token.partition("=")[0] for token in tokens]
    explicit = any(flag in options for flag in ("--store", "--repository", "--profile"))
    versioned = "--json" in tokens
    try:
        args = _parse(tokens, versioned, explicit)
        if sys.platform == "darwin" and (
            explicit or args.command not in _APFS_COMMANDS
        ):
            raise StoreError(
                "UnsupportedRuntime",
                "the experimental APFS profile supports local Saves, diffs and restore recovery",
            )
        if args.command == "doctor":
            result = cli_context.doctor(args.directory)
        elif args.command == "backup" and args.backup_mode in ("inventory", "recover"):
            from . import cli_backup

            result = cli_backup.run(args)
        elif args.command == "carry":
            result = _carry(args)
        elif not explicit and args.command in ("init", "attach", "checkout", "clone"):
            if args.command == "init":
                context, result = cli_context.initialize(args.directory)
            elif args.command == "attach":
                from .transfer_progress import TransferProgress

                key = args.key if args.key is not None else b"yeokcham/cli/continue/v1"
                context, result = cli_context.continue_save(
                    args.directory,
                    args.source,
                    key,
                    progress=TransferProgress(online=False).phase
                    if args.progress
                    else None,
                )
            elif args.command == "checkout":
                origin = cli_context.discover(Path.cwd())
                context, result = cli_context.checkout_accepted(
                    args.directory, origin, args.record
                )
            else:
                from .transfer_progress import TransferProgress

                key = args.key if args.key is not None else b"yeokcham/cli/clone/v1"
                context, result = cli_context.clone(
                    args.directory,
                    args.source,
                    repository=args.repository_id,
                    record=args.record,
                    authority=args.root,
                    epoch=args.epoch,
                    policy=args.policy,
                    ca_file=args.ca_file,
                    key=key,
                    progress=(
                        TransferProgress(online=args.source.startswith("https://"))
                        if args.progress
                        else None
                    ),
                )
            args.repository, args.space = context.repository, context.space
            with GovernedWorkflowReader.open(
                context.store, context.repository
            ) as reader:
                result.update(_reference_fields(reader, CaptureId(context.space, 0)))
        elif not explicit and (
            args.command == "status"
            or (args.command == "history" and args.path is None)
            or (args.command == "diff" and args.from_save is None)
        ):
            with cli_context.open_inspection(
                Path.cwd(), allow_recovery=args.command == "status"
            ) as (context, reader, view):
                _set_context(args, context)
                result = _read(reader, args, view=view)
        elif not explicit and (
            args.command in ("history", "history-verify", "space-list")
            or (args.command == "diff" and not _reference_diff(args))
        ):
            with cli_context.open_context(Path.cwd()) as (context, reader):
                _set_context(args, context)
                result = _read(reader, args)
        else:
            if not explicit:
                _bind_context(args)
            if args.command == "service-run":
                if args.profile == "local":
                    raise ValueError("managed command requires a managed profile")
                return _service(args)
            result = _dispatch(args)
    except (ContentError, StoreError, OSError, ValueError, TypeError) as failure:
        code = (
            failure.code
            if isinstance(failure, (StoreError, ContentError))
            else type(failure).__name__
            if explicit and not versioned
            else "FilesystemError"
            if isinstance(failure, OSError)
            else "InvalidArguments"
        )
        message = str(failure)
        if isinstance(failure, RestorePreviewStale) and not (explicit or versioned):
            target = failure.target
            from shlex import quote

            paths = "".join(
                f" --path {quote(os.fsdecode(b'/'.join(path)))}"
                for path in failure.paths
            )
            command = (
                f"update {failure.record.hex()}" + (" --carry" if failure.carry else "")
                if failure.record is not None
                else f"restore {target.sequence}"
            )
            message = (
                "The workspace changed after this update preview. "
                if failure.record is not None
                else "The workspace changed after this restore preview. "
            ) + (
                f"Run 'yeokcham-v2 {command} --space {target.workspace.hex()}{paths}' "
                "for a fresh preview."
            )
        elif isinstance(failure, StoreError) and not (explicit or versioned):
            message = message.removeprefix(f"{code}: ")
        cli_output.error(code, message, versioned=versioned, legacy=explicit)
        return 1
    paused = result.get("status") in (
        "Paused",
        "paused",
    ) and not args.command.startswith("managed-")
    choice = args.detailed and result.get("status") in (
        "ChoiceRequired",
        "Conflicted",
        "ReviewRequired",
    )
    if result.get("status") == "AlreadyAccepted":
        choice = args.write_intent is not None or args.write_proposal is not None
    if args.json:
        repository = getattr(args, "repository", None)
        space = getattr(args, "space", None)
        print(
            json.dumps(
                cli_output.envelope(
                    args.requested_command,
                    result,
                    outcome="paused"
                    if paused
                    else "choice_required"
                    if choice
                    else "ok",
                    repository=None if repository is None else repository.hex(),
                    space=None if space is None else space.hex(),
                )
            )
        )
    elif explicit:
        print(json.dumps(result))
    else:
        if args.command == "status" and result.get("managed"):
            from . import cli_autosaves

            result["login_service_state"] = cli_autosaves.installed_service_state(
                args.store, args.repository
            )
        space = getattr(args, "space", None)
        for line in cli_output.human(
            args.command,
            result,
            "" if space is None else space.hex(),
            Terminal.detect(),
        ):
            print(line)
    return int(paused or choice)


def _dispatch(args: argparse.Namespace) -> JsonLine:
    if args.command == "auto-saves":
        from . import cli_autosaves

        return cli_autosaves.manage(args.store, args.repository, args.action)
    if args.command == "backup":
        from . import cli_backup

        return cli_backup.run(args)
    if args.command == "private":
        from . import cli_private

        return cli_private.run(args)
    if args.command in (
        "share",
        "publish",
        "team",
        "inbox",
        "catch-up",
    ) or args.command.startswith("workflow-"):
        from . import reference_workflow_cli

        return reference_workflow_cli.run(args)
    if args.command.startswith("rebind-"):
        return _rebind_command(args)
    if args.command == "ignore-explain":
        return _ignore_explain(args)
    if args.command.startswith("managed-"):
        if args.profile == "local":
            raise ValueError("managed command requires a managed profile")
        return _managed_command(args)

    writer_type: type[CopyOutRecoveryStore]
    reader_type: type[CopyOutRecoveryReader]
    if args.profile == "local":
        writer_type, reader_type = CopyOutRecoveryStore, CopyOutRecoveryReader
    else:
        writer_type, reader_type = managed_store_types(args.profile)
    if args.command == "init":
        with writer_type.initialize(args.store, args.repository):
            return {"status": "Initialized", "store": str(args.store)}
    if args.command in (
        "history",
        "history-verify",
        "label",
        "restore-status",
        "copy-out-status",
        "space-list",
        "status",
        "diff",
    ):
        with reader_type.open(args.store, args.repository) as reader:
            return _read(reader, args)
    with (
        writer_type.open(args.store, args.repository) as store,
        reader_type.open(args.store, args.repository) as reader,
    ):
        return _write(store, reader, args)
