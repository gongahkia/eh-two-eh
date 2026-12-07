"""Stable JSON and terminal rendering for the shared CLI operations."""

import argparse
import json
import os
import sys
import time
from collections.abc import Iterator
from typing import Never, cast

from .terminal import Terminal, cells

Fields = dict[str, object]


class Parser(argparse.ArgumentParser):
    json_errors = False

    def error(self, message: str) -> Never:
        if self.json_errors:
            error("InvalidArguments", message, versioned=True, legacy=False)
            self.exit(2)
        super().error(message)


def error(code: str, message: str, *, versioned: bool, legacy: bool) -> None:
    if versioned:
        output = {"version": 1, "outcome": "error", "code": code, "error": message}
        print(json.dumps(output), file=sys.stderr)
    elif legacy:
        print(json.dumps({"error": message, "code": code}), file=sys.stderr)
    else:
        print(f"Error: {_safe(message)}", file=sys.stderr)


def envelope(
    command: str,
    result: Fields,
    *,
    outcome: str = "ok",
    repository: str | None = None,
    space: str | None = None,
) -> Fields:
    value: Fields = {
        "version": 1,
        "command": command,
        "outcome": outcome,
        "result": result,
    }
    if repository is not None:
        value["repository"] = repository
    if space is not None:
        value["space"] = space
    return value


def _safe(value: object) -> str:
    text = str(value)
    return "".join(
        character if character.isprintable() else ascii(character)[1:-1]
        for character in text
    )


def _rows(value: object) -> list[Fields]:
    return cast(list[Fields], value)


def _storage_report(result: Fields, terminal: Terminal) -> Iterator[str]:
    free = cast(int, result["available_bytes"])
    yield f"Available on the private Store filesystem: {free:,} bytes."
    if free == 0:
        yield "Free space on the Store filesystem before making another Save or backup."
    if "destination" in result:
        yield from _identity("Backup destination", result["destination"], terminal)
        destination_free = cast(int | None, result["destination_available_bytes"])
        if destination_free is None:
            yield "Backup destination is unavailable."
        else:
            yield f"Available on the backup destination: {destination_free:,} bytes."
            if destination_free == 0:
                yield "Free space on the backup destination or choose another destination."
    yield f"Retained private Saves: {result['retained_saves']} across {result['spaces']} Spaces."
    yield f"Saves without an active verified backup receipt: {result['saves_without_active_receipt']}."
    yield f"Pending Saves: {result['pending_saves']}."
    yield f"Active restores: {result['active_restores']}."
    yield f"Unfinished staged restores: {result['unfinished_staged_restores']}."
    yield f"Unfinished backups: {result['unfinished_backups']}."
    if result["unfinished_staged_restores"]:
        yield "Run status in the affected checkout for its recovery instructions."
    for row in _rows(result["backup_requests"]):
        yield f"Backup request #{row['generation']} · {row['state']} · {row['saves']} Saves"
        if row["manifest"] is not None:
            yield from _identity("Manifest", row["manifest"], terminal)
        else:
            yield from _identity("Request key (--key-hex)", row["key_hex"], terminal)
        if row["base_manifest"] is not None:
            yield from _identity("Required full base", row["base_manifest"], terminal)
        elif not row["dependency_known"]:
            yield "Dependency unknown. Resume this request or use backup track."
        if row["depending_requests"]:
            yield f"  Active backup requests depending on this archive: {row['depending_requests']}."
        if "replacement_generations" in row:
            requests = ", ".join(
                f"#{generation}"
                for generation in cast(list[int], row["replacement_generations"])
            )
            yield f"  Replaced by backup requests {requests}."
        elif row["replacement_generation"] is not None:
            yield f"  Replaced by backup request #{row['replacement_generation']}."
    if result["next_before"] is not None:
        yield f"Use --before {result['next_before']} to see earlier requests."
    if result["backup_requests"]:
        yield "Coverage and dependencies shown here come from this Store's records."
    scan = cast(dict[str, Fields] | None, result["object_scan"])
    if scan is None:
        if "scan_blocked" in result:
            yield from terminal.wrap(
                "Object scan blocked. " + _safe(result["scan_blocked"])
            )
        else:
            yield "Use backup storage --scan to check the retained object closure."
        return
    for key, label, action in (
        ("unreachable", "Unrooted objects", "--quarantine"),
        ("quarantined", "Quarantined objects", "--purge-quarantined"),
    ):
        entry = scan[key]
        size = cast(int, entry["logical_bytes"])
        yield f"{label}: {entry['count']} ({size:,} logical bytes)."
        for identity in cast(list[str], entry["ids"]):
            yield from _identity("Object", identity, terminal)
        if entry["ids"]:
            yield f"Use backup storage {action} OBJECT with exact IDs."
        if entry["next_after"]:
            yield from _identity(
                "Continue scan (--after-object)", entry["next_after"], terminal
            )


def _archive_inventory(result: Fields, terminal: Terminal) -> Iterator[str]:
    yield "Archive receipt, manifest and metadata verified."
    yield "Recovery reads and verifies the archived file contents."
    yield from _identity("Manifest", result["manifest"], terminal)
    if "base_manifest" in result:
        yield from _identity(
            "Required base manifest", result["base_manifest"], terminal
        )
    yield f"{result['save_count']} private Saves across {result['space_count']} Spaces."
    ranged = bool(result.get("save_range"))
    if ranged:
        selection = cast(Fields, result["save_range"])
        yield f"Standalone private Save range #{selection['first']} through #{selection['last']}."
    if result["shared_record"] is not None:
        yield from _identity(
            "Archived shared record", result["shared_record"], terminal
        )
    if result["whole_history_limit"]:
        reason = _safe(result["whole_history_limit"])
        yield "Use selective recovery for this archive."
        yield from terminal.wrap(reason[:1].upper() + reason[1:] + ".")
    elif result["shared_record"] is not None:
        yield from terminal.paragraph(
            "Whole-history recovery needs the matching --peer-checkpoint and an independent "
            "trust reference. Use --trust-file, --trust or the four individual peer pins."
        )
        pending = cast(list[str], result.get("pending_review", []))
        if pending:
            yield "These revisions were outside accepted history at backup time."
            for record in pending:
                yield from _identity("Request the original offer for", record, terminal)
            if result.get("more_pending_review"):
                yield "Other unaccepted revisions were also recorded."
        yield from terminal.paragraph(
            "Whole-history recovery restores accepted history. Get a current signed "
            "invitation before resuming pending review or acceptance."
        )
    else:
        yield "The metadata supports recovering the retained private history."
    saves = _rows(result["saves"])
    if not saves:
        yield "No more Saves in this selection."
    space = None
    for row in saves:
        if space != row["space"]:
            space = row["space"]
            yield from _identity("Space", space, terminal)
        current = ""
        if row["archived_current"]:
            current = " (last in range)" if ranged else " (current at backup)"
        yield f"Private Save #{row['save']}{current}"
        yield from _identity("Exact Save reference", row["reference"], terminal)
    if result["next_after"] is not None:
        yield from _identity("Next page (--after)", result["next_after"], terminal)
    if saves and ranged:
        yield from terminal.paragraph(
            "Open the last Save in this range with backup recover --current DIRECTORY."
        )
    elif saves:
        yield from terminal.wrap(
            "Open the archived current Save with backup recover --current DIRECTORY. "
            "Use the same pins and add --space SPACE if there is more than one current Save."
        )
        yield from terminal.wrap(
            "To recover one Save, run backup recover with the same pins and --save REFERENCE."
        )
        if result.get("base_manifest"):
            yield "Supply the required full archive to backup recover with --base."


def _inbox_action(item: Fields, terminal: Terminal) -> Iterator[str]:
    paths = cast(list[str], item["selected_paths"])
    if paths:
        yield from terminal.wrap("  Paths  " + ", ".join(map(_safe, paths)))
    guidance = {
        "AuthorUnavailable": "The author is no longer eligible under current team authorization. Retain this item as evidence.",
        "PrepareAgain": "Authority changed. Use share --prepare with the original Save and a new request key.",
        "InspectHandoff": "Run yeokcham-v2 publish REFERENCE to inspect before signing.",
        "InspectProposal": "Run yeokcham-v2 preview RECORD to check this exact selection and its review.",
        "CompareWithCurrent": "Published against a different base. Run yeokcham-v2 preview RECORD to compare against current shared history.",
        "CatchUp": "Run yeokcham-v2 catch-up before reviewing this revision.",
        "Reconcile": "Run yeokcham-v2 reconcile before reviewing this revision.",
    }
    yield from terminal.wrap("  " + guidance[cast(str, item["action"])])


def _age(timestamp: int) -> str:
    seconds = (time.time_ns() - timestamp) // 1_000_000_000
    if seconds < 0:
        return "clock timestamp is in the future"
    if seconds < 5:
        return "just now"
    for unit, width in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= width:
            count = seconds // width
            return f"{count} {unit}{'s' if count != 1 else ''} ago"
    return f"{seconds} seconds ago"


def _status(result: Fields, terminal: Terminal) -> Iterator[str]:
    attached = cast(Fields, result["attachment"])
    cursor = cast(Fields | None, result["cursor"])
    managed = cast(Fields | None, result["managed"])
    if attached["path"] and attached["placement"] != "MatchingDestination":
        for line in terminal.wrap(
            f"Blocked: {attached['placement']}. See rebind-status."
        ):
            yield terminal.paint(line, "1;31")
    restore = cast(Fields | None, result["restore"])
    if restore:
        yield f"Restore #{restore['target_save']}: {restore['phase']}"
        if restore["reason"]:
            for line in terminal.wrap(f"Blocked: {_safe(restore['reason'])}"):
                yield terminal.paint(line, "1;31")
        yield "Inspect the restore"
        yield from terminal.shell(
            [
                "yeokcham-v2",
                "restore-status",
                "--space",
                str(result["space"]),
                "--key-hex",
                str(restore["key_hex"]),
            ]
        )
    if managed and managed.get("failure"):
        for line in terminal.wrap(
            "Automatic Saves blocked. " + _safe(managed["failure"])
        ):
            yield terminal.paint(line, "1;31")
    working = result.get("working_state", "unknown")
    if cursor is not None and working == "clean":
        yield f"Working files match private Save #{cursor['save']}."
    elif cursor is not None and working == "modified":
        yield f"You have unsaved changes since private Save #{cursor['save']}."
        yield "Run yeokcham-v2 diff to see them."
    elif result.get("working_check") == "recorded":
        yield from terminal.wrap(
            "Working files unchecked. Run yeokcham-v2 status for a live check."
        )
    else:
        yield from terminal.wrap(
            "Working files unchecked."
            + (
                " " + _safe(result["working_reason"])
                if result.get("working_reason")
                else ""
            )
        )
    yield from _identity("Space", result["space"], terminal)
    if attached["path"]:
        yield from terminal.wrap(_safe(attached["path"]))
    if cursor is not None:
        yield f"Current private Save #{cursor['save']}  {str(cursor['state'])[:12]}"
    pending = result["pending_saves"]
    if pending:
        yield from terminal.wrap(
            f"Pending: {pending} Save request(s) for the current history position"
        )
    if managed:
        service = result.get("login_service_state")
        if service:
            yield f"Automatic Saves login service: {_safe(service)}"
        if managed["status"] == "Paused":
            yield "Automatic Saves are paused for this Space."
        checked = managed["checked_ns"]
        save = managed["last_save"]
        if isinstance(checked, int):
            age = _age(checked)
            if managed["failure"]:
                yield f"Last automatic check was blocked ({age})."
                if save is not None:
                    yield from terminal.wrap(
                        f"Last successful automatic check matched private Save #{save}."
                    )
            elif save is not None:
                yield from terminal.wrap(
                    f"Last automatic check matched private Save #{save} ({age})."
                )
            else:
                yield f"Last automatic check was {age}."
        else:
            yield "No automatic check recorded yet."
        if managed["status"] == "Waiting" and service not in ("active", "activating"):
            yield from terminal.wrap(
                "Enable the login service with yeokcham-v2 auto-saves enable, "
                "or run yeokcham-v2 service-run in the foreground."
            )
    accepted = cast(Fields | None, result["accepted"])
    if accepted:
        selected = accepted["record"]
        base = result.get("checkout_base")
        if base is not None and base != selected:
            yield from _identity("Checkout and publication base", base, terminal)
            yield from _identity(
                "Selected shared record for review", selected, terminal
            )
        else:
            label = (
                "Checkout base and selected review record"
                if base is not None
                else "Selected shared record for review"
            )
            yield from _identity(label, selected, terminal)
        heads = cast(list[str], accepted["heads"])
        if len(heads) > 1:
            yield from terminal.wrap(
                "Shared history has multiple accepted heads. See workflow-status."
            )
        elif heads:
            if heads[0] == base and heads[0] != selected:
                yield from terminal.wrap(
                    "Reviewers can run yeokcham-v2 catch-up to select this checkout's base."
                )
            elif heads[0] != selected:
                yield from _identity("Received shared record", heads[0], terminal)
                yield "Reviewers can run yeokcham-v2 catch-up to select it."
            if heads[0] != (base or selected):
                if base is not None and working != "modified":
                    yield "Use update RECORD to preview an exact accepted successor."
                else:
                    if base is not None:
                        yield "To keep private edits, preview with update RECORD --carry."
                    yield from terminal.wrap(
                        "To work on that version separately, use checkout RECORD DIRECTORY."
                    )
    else:
        yield "No shared history yet."


def _diff(result: Fields, terminal: Terminal) -> Iterator[str]:
    left, right = (cast(Fields, result[side]) for side in ("from", "to"))
    if not right.get("working") and left.get("space") != right.get("space"):
        for label, side in (("From", left), ("To", right)):
            yield from terminal.paragraph(
                f"{label} Save #{side['save']} in Space {_safe(side['space'])}"
            )
    else:
        target = "working files" if right.get("working") else f"#{right['save']}"
        yield from terminal.wrap(f"Save #{left['save']} → {target}")
    yield from _render_changes(result, terminal)


def _render_changes(result: Fields, terminal: Terminal) -> Iterator[str]:
    from .diff_presentation import render_patch

    changes = _rows(result["changes"])
    if not changes:
        yield "No changes."
    for change in changes:
        for title in terminal.wrap(f"{change['change']}  {_safe(change['path'])}"):
            yield terminal.paint(title, "1")
        if change.get("patch"):
            yield from render_patch(cast(list[str], change["patch"]), terminal)
        else:
            for side in ("before", "after"):
                item = cast(Fields | None, change[side])
                if item is not None:
                    kind = item["mode"] or item["kind"]
                    label = f"  {side:<6} {kind}"
                    if item["content"]:
                        yield from _identity(label, item["content"], terminal)
                    else:
                        yield label
    if result["next_after_path_hex"]:
        yield from _identity(
            "Next page (--after-path-hex)", result["next_after_path_hex"], terminal
        )


def _restore_preview(result: Fields, space: str, terminal: Terminal) -> Iterator[str]:
    update = "target_record" in result
    target = "the accepted record" if update else f"Save #{result['target']}"
    if result.get("carried"):
        target = "the previewed merge"
    title = (
        "Update this checkout"
        if update
        else f"Restore selected files from {target}"
        if result.get("paths")
        else f"Restore {target} preview"
    )
    yield terminal.paint(title, "1;36")
    if update:
        yield from _identity("Accepted record", result["target_record"], terminal)
    for field, label in (
        ("team_changes", "Team changes"),
        ("private_changes", "Private edits"),
        ("conflicts", "Conflicting files"),
    ):
        paths = cast(list[str], result.get(field, []))
        if paths:
            yield label
            for path in paths:
                yield from terminal.wrap(_safe(path), prefix="  ", continuation="  ")
    if result.get("status") == "ChoiceRequired":
        yield "Repeat the update --carry preview with --keep-team PATH or"
        yield "--take-private PATH for each conflict."
        return
    if result["actions"]:
        for row in _rows(result["actions"]):
            path = _safe(row["path"])
            match row["kind"]:
                case "exchange":
                    action = f"Would replace {path} with its version from {target}."
                case "install":
                    action = f"Would add {path} from {target}."
                case "retain":
                    action = f"Would remove {path} from working files."
                case _:
                    raise ValueError("unknown restore action")
            yield from terminal.wrap(action, prefix="  ", continuation="  ")
    else:
        yield "No path changes."
    if result.get("carried"):
        yield from _render_changes(cast(Fields, result["comparison"]), terminal)
        yield from _identity("Result snapshot", result["target_state"], terminal)
    yield from _identity(
        "Working State kept", result["retained_working_state"], terminal
    )
    yield from _identity(
        "Operation" if update else "Restore operation", result["operation"], terminal
    )
    yield "To apply the preview, run:"
    yield from terminal.shell(
        [
            "yeokcham-v2",
            "update" if update else "restore",
            "--space",
            space,
            "--key-hex",
            str(result["key_hex"]),
            "--confirm",
            str(result["confirm"]),
        ]
    )


def _identity(label: str, value: object, terminal: Terminal) -> Iterator[str]:
    text = _safe(value)
    if cells(label) + cells(text) + 2 <= terminal.columns:
        yield f"{label}: {text}"
    else:
        yield f"{label}:"
        # Keep an exact ID or handoff reference as one copyable token.
        yield text


def _history(result: Fields, space: str, terminal: Terminal) -> Iterator[str]:
    yield from _identity("History for Space", space, terminal)
    rows = _rows(result["saves"])
    visible = {cast(int, row["save"]) for row in rows}
    cursor = result["cursor"]
    pennant = terminal.color and terminal.utf8
    flag, arrow = ("▐▀▀▘", "←") if pennant else ("|>", "<-")
    rail, node, horizontal, crossing = (
        ("│", "○", "─", "┼") if pennant else ("|", "o", "-", "|")
    )
    left_turn, left_join, right_turn, right_join = (
        ("╯", "├", "╰", "┤") if pennant else ("/", "+", "\\", "+")
    )
    lane_width = 4 if pennant else 3

    def mark_current(line: str) -> str:
        if not pennant:
            return terminal.paint(line, "1;36")
        artwork = terminal.paint("▐", "33") + terminal.paint("▀▀▘", "36")
        return line.replace(flag, artwork, 1).replace(
            " current", terminal.paint(" current", "36"), 1
        )

    if cursor is not None and cursor not in visible:
        for line in terminal.wrap(f"{flag} #{cursor}  current (outside this page)"):
            yield mark_current(line)
    if not rows:
        yield "No Saves on this page." if cursor is not None else "No Saves yet."
        return
    lanes: list[int | None] = []
    for row in sorted(rows, key=lambda item: cast(int, item["save"]), reverse=True):
        save, parent = cast(int, row["save"]), cast(int | None, row["parent"])
        if save not in lanes:
            if None in lanes:
                lanes[lanes.index(None)] = save
            else:
                lanes.append(save)
        lane = lanes.index(save)
        current = save == cursor
        marker = flag if current else node
        gutter = [
            (rail if occupied is not None else "").ljust(lane_width)
            for occupied in lanes
        ]
        gutter[lane] = marker.ljust(lane_width)
        compact = len(gutter) * lane_width > terminal.columns // 3
        prefix = gutter[lane] if compact else "".join(gutter)
        if pennant:
            prefix = prefix.rstrip().ljust(lane_width) + " "
        origin = f" {arrow} #{parent}" if parent is not None else ""
        state = str(row["state"])[:12]
        tail = f"#{save}{origin}  {state}" + ("  current" if current else "")
        for line in terminal.wrap(tail, prefix=prefix, continuation=" " * len(prefix)):
            yield mark_current(line) if current else line

        if parent in visible and parent in lanes:
            target = lanes.index(parent)
            start, end = sorted((lane, target))
            if not compact:
                line = horizontal * (lane_width - 1)
                for column in range(start + 1, end):
                    gutter[column] = (
                        crossing if lanes[column] is not None else horizontal
                    ) + line
                if target == start:
                    gutter[target] = left_join + line
                    gutter[lane] = left_turn.ljust(lane_width)
                else:
                    gutter[lane] = right_turn + line
                    gutter[target] = right_join.ljust(lane_width)
                yield terminal.paint("".join(gutter).rstrip(), "2")
            lanes[lane] = None
        else:
            lanes[lane] = parent if parent in visible else None
        while lanes and lanes[-1] is None:
            lanes.pop()


def human(
    command: str, result: Fields, space: str, terminal: Terminal
) -> Iterator[str]:
    match command:
        case "status":
            yield from _status(result, terminal)
        case "history" if "path" in result:
            yield from _identity("Path history", _safe(result["path"]), terminal)
            for row in _rows(result["saves"]):
                yield f"Save #{row['save']}  {row['change']}"
                yield from _identity("Reference", row["reference"], terminal)
                if row.get("previous_reference"):
                    yield from _identity(
                        "Before removal", row["previous_reference"], terminal
                    )
            if not result["saves"]:
                yield "No matching Saves in this page."
            if result["next_before"] is not None:
                yield f"Continue this path search with --before {result['next_before']}."
        case "history":
            yield from _history(result, space, terminal)
        case "label":
            if "labels" in result:
                for row in _rows(result["labels"]):
                    yield from _identity(_safe(row["name"]), row["reference"], terminal)
                if not result["labels"]:
                    yield "No private labels on this page."
                if result["next_after"] is not None:
                    yield f"Continue listing labels with --after {_safe(result['next_after'])}."
            else:
                yield from _identity("Private label", _safe(result["name"]), terminal)
        case "diff":
            yield from _diff(result, terminal)
        case "restore-plan" | "update-plan":
            yield from _restore_preview(result, space, terminal)
        case "restore-status":
            if result.get("target_record"):
                yield f"Checkout update · {result['status']}"
                yield from _identity(
                    "Accepted record", result["target_record"], terminal
                )
                if "updated_save" in result:
                    yield f"Applied as private Save #{result['updated_save']}."
                elif result.get("update_recovered"):
                    yield "Recovery completed. The checkout still uses its previous team base."
            elif result.get("paths"):
                yield f"Restore selected files from Save #{result['target_save']} · {result['status']}"
            else:
                yield f"Restore to Save #{result['target_save']} · {result['status']}"
            yield from _identity("Target snapshot", result["target_state"], terminal)
            yield from _identity(
                f"Snapshot at private Save #{result['source_save']} before restore",
                result["source_state"],
                terminal,
            )
            if result.get("retained_working_state"):
                yield from _identity(
                    "Working files retained before restore",
                    result["retained_working_state"],
                    terminal,
                )
            yield from _identity("Operation", result["operation"], terminal)
            if result.get("reason"):
                restore_reason = (
                    "The interrupted file move could not be verified against its recorded state."
                    if result["reason"] == "pair-unverified"
                    else _safe(result["reason"])
                )
                yield from terminal.wrap("Blocked  " + restore_reason)
            if result["status"] == "paused" and result["action"] in (
                "apply-pause",
                "materialize-pause",
            ):
                yield "Preview keeping the current files before choosing how to recover."
                yield from terminal.shell(
                    [
                        "yeokcham-v2",
                        "restore-recovery-plan",
                        "--space",
                        space,
                        "--key-hex",
                        str(result["key_hex"]),
                        "--serial",
                        str(result["serial"]),
                        "--mode",
                        "keep-current",
                    ]
                )
            elif result.get("plan") and result["status"] in (
                "prepared",
                "applying",
                "materialized",
                "Switched",
            ):
                yield "To recheck and continue, repeat the exact confirmation."
                yield from terminal.shell(
                    [
                        "yeokcham-v2",
                        "update" if result.get("target_record") else "restore",
                        "--space",
                        space,
                        "--key-hex",
                        str(result["key_hex"]),
                        "--confirm",
                        str(result["plan"]),
                    ]
                )
            elif result["status"] == "paused":
                yield from terminal.wrap(
                    "Inspect the blocker before retrying. See restore-resume --help and the recovery guide."
                )
        case "restore" | "update" | "restore-resume" | "restore-recover" if (
            result["status"] == "paused"
        ):
            operation = "Checkout update" if result.get("target_record") else "Restore"
            yield f"{operation} paused. Use its recorded status to choose the next step."
            yield from terminal.shell(
                [
                    "yeokcham-v2",
                    "restore-status",
                    "--space",
                    space,
                    "--key-hex",
                    str(result["key_hex"]),
                ]
            )
        case "update" | "restore-resume" if "updated_save" in result:
            save = result["updated_save"]
            message = (
                f"This update was already applied as private Save #{save}."
                if result.get("replayed")
                else f"Updated this checkout to private Save #{save}."
            )
            yield terminal.paint(message, "1;36")
            yield from _identity("Accepted record", result["target_record"], terminal)
            yield from _identity("Snapshot", result["target_state"], terminal)
        case "restore-recover" | "restore-resume" if result.get("update_recovered"):
            yield "Recovery completed. The checkout still uses its previous team base."
        case "restore" if result.get("paths") and result["status"] == "Done":
            yield terminal.paint(
                f"Restored selected files from Save #{result['target_save']}.", "1;36"
            )
            yield f"Private Save #{result['source_save']} remains current."
        case "save":
            message = (
                f"Saved privately as #{result['save']}."
                if result["status"] == "Saved"
                else f"Working files already match private Save #{result['save']}."
            )
            yield terminal.paint(message, "1;36")
        case "doctor":
            yield "Runtime and workspace paths are ready."
            yield from _identity("Workspace", result["path"], terminal)
            yield from _identity(
                "Private state directory", result["state_path"], terminal
            )
            for warning in cast(list[str], result["warnings"]):
                yield from terminal.wrap(_safe(warning))
        case "init" | "attach" | "clone":
            yield terminal.paint(f"{result['status']}: Save #{result['save']}", "1;36")
            if result.get("path"):
                yield from terminal.wrap(_safe(result["path"]))
        case "checkout":
            yield "Opened an accepted record as private Save #0."
            yield from _identity("Accepted record", result["record"], terminal)
            yield from terminal.wrap(_safe(result["path"]))
        case "space-list":
            spaces = _rows(result["spaces"])
            if not spaces:
                yield "No Spaces on this page."
            for row in spaces:
                yield from _identity("Space", row["space"], terminal)
                if row.get("recorded_path") is not None:
                    yield from _identity(
                        "Recorded checkout", row["recorded_path"], terminal
                    )
                else:
                    yield "Detached Space."
                if row["cursor"] is not None:
                    yield f"Current private Save #{row['cursor']}."
            if result["next_after"] is not None:
                yield from _identity(
                    "Next page (--after)", result["next_after"], terminal
                )
        case "carry":
            if result["status"] == "Carried":
                yield f"Created a separate checkout at private Save #{result['save']}."
                yield from terminal.wrap(_safe(result["path"]))
            elif result["status"] == "Conflicted":
                yield "These files need a choice before creating the checkout."
                for conflict_path in cast(list[str], result["conflicts"]):
                    yield from terminal.wrap(f"  {_safe(conflict_path)}")
                yield "Repeat carry with --keep-current PATH or --take-private PATH for each conflict."
            else:
                yield from _render_changes(cast(Fields, result["comparison"]), terminal)
                yield from _identity("Carry result", result["state"], terminal)
                yield "Repeat with --to DIRECTORY --confirm STATE using the result above."
        case "workflow-status" if result["status"] == "AlreadyAccepted":
            yield "Signed shared history already includes these revisions."
            for revision, records in cast(
                dict[str, list[str]], result["accepted_in"]
            ).items():
                yield from _identity("Revision", revision, terminal)
                for record in records:
                    yield from _identity("Accepted in", record, terminal)
            yield from terminal.paragraph(
                "Run catch-up to check your selected shared record. Preview any "
                "remaining revisions separately before signing."
            )
        case "workflow-status" if "selected" in result or "heads" in result:
            selection_conflict = result["status"] == "Conflicted" and bool(
                result.get("selected")
            )
            merge_limit = cast(Fields, result.get("merge_limit", {}))
            if selection_conflict:
                yield (
                    "Selected revisions have unresolved conflicts."
                    if result.get("resolution_available")
                    else "Selected revisions conflict and cannot be accepted together."
                )
            elif merge_limit:
                limit_path = os.fsdecode(
                    b"/".join(
                        bytes.fromhex(part)
                        for part in cast(list[str], merge_limit["path_hex"])
                    )
                )
                yield from terminal.wrap(
                    f"{_safe(limit_path)} has {merge_limit['observed']} competing changes."
                )
                yield from terminal.wrap(
                    f"Automatic merging checks up to {merge_limit['limit']} per path."
                )
            elif result["status"] == "ProposalPrepared" and result.get(
                "resolution_choices"
            ):
                yield "Resolution proposal prepared."
            elif (
                result["status"] == "ReviewRequired"
                or result.get("review_status") == "ReviewRequired"
            ):
                yield "Review required before acceptance."
            elif result["status"] == "Ready" and result.get("review_context"):
                yield "Ready for acceptance."
            elif result["status"] == "PublishedRevision":
                yield "Published revision against its exact base."
            else:
                yield _safe(result["status"])
            reason = result.get("reason")
            if (
                reason
                and not merge_limit
                and (not selection_conflict or reason != "content-or-structure")
            ):
                yield from terminal.wrap(_safe(reason))
            for field in (
                "parent",
                "record",
                "state",
                "review_request",
                "review_context",
            ):
                if field in result:
                    yield from _identity(
                        field.replace("_", " ").capitalize(), result[field], terminal
                    )
            signing_fingerprints = cast(Fields, result.get("signing_fingerprints", {}))
            conflict_lines: dict[str, list[Fields]] = {}
            for alternative in _rows(result.get("conflict_lines", [])):
                conflict_lines.setdefault(cast(str, alternative["record"]), []).append(
                    alternative
                )
            for field in ("selected", "heads"):
                for identity in cast(list[str], result.get(field, [])):
                    yield from _identity(
                        "Selected" if field == "selected" else "Head",
                        identity,
                        terminal,
                    )
                    if field == "selected" and identity in signing_fingerprints:
                        yield from _identity(
                            "Signing key", signing_fingerprints[identity], terminal
                        )
                    for alternative in conflict_lines.get(identity, []):
                        path_label = _safe(alternative["path"])
                        proposed = _safe(
                            json.dumps(alternative["line"], ensure_ascii=False)
                        )
                        label = "Proposed line" if field == "selected" else "Line"
                        yield from terminal.wrap(f"{label} in {path_label}  {proposed}")
            sources = cast(list[list[str]], result.get("conflict_sources", []))
            for choice in _rows(result.get("resolution_choices", [])):
                yield from terminal.wrap("Chosen revision for " + _safe(choice["path"]))
                yield from _identity("Revision", choice["record"], terminal)
            for index, conflict in enumerate(
                cast(list[list[str] | Fields], result.get("conflicts", []))
            ):
                path = (
                    conflict["path"]
                    if isinstance(conflict, dict)
                    else os.fsdecode(
                        b"/".join(bytes.fromhex(part) for part in conflict)
                    )
                )
                yield from terminal.wrap("Conflict  " + _safe(path))
                if index < len(sources):
                    for record in sources[index]:
                        yield from _identity("Related revision", record, terminal)
            if selection_conflict or merge_limit:
                guidance = (
                    "Run yeokcham-v2 preview RECORD to read a revision's full diff."
                    if conflict_lines
                    else "Run yeokcham-v2 preview RECORD for each revision to compare its changes."
                )
                yield from terminal.wrap(guidance)
                if result.get("resolution_available"):
                    yield from terminal.wrap(
                        "Repeat preview with --choose PATH=RECORD for each conflicting path."
                    )
                else:
                    yield from terminal.wrap(
                        "Select compatible revisions or share a revised proposal."
                    )
            elif result.get("reconciliation") and result.get("conflicts"):
                yield "Repeat reconcile with --choose PATH=HEAD for each conflict."
            if "comparison" in result:
                yield from _render_changes(cast(Fields, result["comparison"]), terminal)
            else:
                for change in _rows(result.get("changes", [])):
                    yield from terminal.wrap("Changed   " + _safe(change["path"]))
            if result.get("intent_file"):
                yield from terminal.wrap(
                    "Acceptance intent saved to " + _safe(result["intent_file"])
                )
            if result.get("proposal_file"):
                yield from terminal.wrap(
                    "Review proposal saved to " + _safe(result["proposal_file"])
                )
                if result.get("reconciliation"):
                    yield "Have a different team member run yeokcham-v2 review approve --reconcile FILE with their signing key."
                elif result.get("resolution_choices"):
                    yield "Have an independent reviewer inspect with preview --resolution FILE and approve with review approve --resolution FILE."
            elif (
                result.get("resolution_choices")
                and not result.get("review_request")
                and not selection_conflict
            ):
                yield "Add --author KEY --write-proposal FILE to prepare the resolution for review."
            if result.get("signing_bytes_hex") and not result.get("intent_file"):
                yield "Use --write-intent FILE to keep this exact preview for acceptance."
        case "team":
            if result["status"] == "MembershipReceipts":
                yield from _identity("Authority epoch", result["epoch"], terminal)
                yield from _identity("Review policy", result["policy"], terminal)
                for member in cast(list[Fields], result["members"]):
                    state = (
                        "Confirmed" if member["confirmed"] else "No receipt recorded"
                    )
                    yield from _identity(state, member["peer"], terminal)
                yield "Use team record-receipt FILE to record a signed receipt sent by a teammate."
            elif result["status"] == "MembershipReceiptWritten":
                yield "Signed receipt for verified membership."
                yield "Send the receipt file to the team operator."
                yield from _identity("Receipt file", result["file"], terminal)
                yield from _identity("Peer key", result["peer"], terminal)
                yield from _identity("Authority epoch", result["epoch"], terminal)
                yield from _identity("Review policy", result["policy"], terminal)
            elif result["status"] in (
                "MembershipReceiptRecorded",
                "MembershipReceiptUnchanged",
            ):
                yield (
                    "Verified and recorded the peer's membership receipt."
                    if result["status"] == "MembershipReceiptRecorded"
                    else "The peer's verified membership receipt was already recorded."
                )
                yield from _identity("Peer key", result["peer"], terminal)
                yield from _identity("Authority epoch", result["epoch"], terminal)
                yield from _identity("Review policy", result["policy"], terminal)
                if not result["current"]:
                    yield "This receipt covers an earlier membership update."
                yield "Use team receipts to see confirmations for current membership."
            elif result["status"] == "TeamReady":
                yield "Team initialized with an empty shared history. One independent approval is required."
                yield from _identity("Genesis record", result["record"], terminal)
                yield "Run invite with the reviewer's signing key to offer the current accepted history."
            elif result["status"] in ("ReviewerReplaced", "ReviewerUnchanged"):
                yield (
                    "Installed the replacement reviewer."
                    if result["status"] == "ReviewerReplaced"
                    else "This replacement is already current."
                )
                yield from _identity("Accepting reviewer", result["reviewer"], terminal)
                yield from _identity("Authority epoch", result["epoch"], terminal)
                yield "Send a new invitation signed by a current accepting reviewer and deliver its trust reference separately."
            else:
                if result["status"] == "PublisherUnchanged":
                    state = "authorized" if result["authorized"] else "absent"
                    yield f"Publisher was already {state}."
                elif result["authorized"]:
                    yield "Publisher authorized in this checkout."
                else:
                    yield "Publisher authorization removed from this checkout."
                yield from _identity("Signing key", result["publisher"], terminal)
                yield from _identity("Authority epoch", result["epoch"], terminal)
                yield from terminal.wrap(
                    "Run invite with the reviewer's signing key, then have existing peers run receive DIRECTORY --trust REFERENCE to update."
                )
        case "workflow-offer" if "clone_trust" in result:
            yield from _identity("Offered record", result["record"], terminal)
            yield "Send this trust reference over a separate trusted channel."
            yield from _identity("Clone trust", result["clone_trust"], terminal)
        case "workflow-receive" if "offered_record" in result:
            yield "Verified team invitation."
            yield from _identity(
                "Offered shared record", result["offered_record"], terminal
            )
            yield from _identity(
                "Selected shared record for review", result["record"], terminal
            )
            yield from _identity("Authority epoch", result["authority_epoch"], terminal)
            yield from terminal.wrap(
                "To acknowledge this update, run yeokcham-v2 team acknowledge --help."
            )
            if result["offered_record"] != result["record"]:
                yield from terminal.wrap(
                    "To open the offered version in a new checkout, use clone with this invitation."
                )
                yield "In a clean team checkout, preview with yeokcham-v2 update RECORD."
                yield "Add --carry to preview keeping private edits in that checkout."
            heads = cast(list[str], result["heads"])
            if len(heads) > 1:
                yield "Shared history has multiple accepted heads. Run yeokcham-v2 reconcile."
            elif heads and heads[0] != result["record"]:
                yield "Reviewers can run yeokcham-v2 catch-up to select the newest received record."
        case "inbox":
            prepared = cast(list[Fields], result["prepared"])
            proposals = cast(list[Fields], result["proposals"])
            if result["review"] == "NoTeam":
                yield "This project has no shared history. See yeokcham-v2 team init --help."
                return
            if prepared:
                yield "Prepared for signing"
                for item in prepared:
                    yield f"  Save #{item['save']} · {item['paths']} path(s) · {item['author']}"
                    yield from _identity(
                        "  Publication reference", item["reference"], terminal
                    )
                    yield from _inbox_action(item, terminal)
            if proposals:
                yield "Proposals outside accepted history"
                for item in proposals:
                    yield f"  {item['paths']} path(s) · {item['author']}"
                    yield from _identity("  Revision", item["record"], terminal)
                    yield from _identity("  Published against", item["basis"], terminal)
                    yield from _inbox_action(item, terminal)
                yield "Inspect a proposal with yeokcham-v2 preview RECORD --published."
            if not prepared and not proposals:
                yield "No unsigned publications or proposals on this page."
            if result["review"] == "Behind":
                yield "Shared review is behind. Run yeokcham-v2 catch-up."
            elif result["review"] == "Diverged":
                yield "Shared history has multiple accepted heads. Run yeokcham-v2 reconcile."
            for field, option in (
                ("next_prepared", "--after-prepared"),
                ("next_proposal", "--after-proposal"),
            ):
                if result.get(field):
                    yield from terminal.wrap(
                        f"More entries. Run yeokcham-v2 inbox {option} {result[field]}"
                    )
        case "catch-up":
            status = result["status"]
            if status == "ChoiceRequired":
                yield "Shared history has multiple accepted heads. Run yeokcham-v2 reconcile."
                for head in cast(list[str], result["heads"]):
                    yield from _identity("Received head", head, terminal)
            elif status == "CatchUpAvailable":
                yield from _identity(
                    "Selected shared record for review", result["record"], terminal
                )
                yield from _identity("Record to select", result["target"], terminal)
                yield from terminal.wrap(
                    "Run yeokcham-v2 catch-up --record RECORD --author REVIEWER.pub "
                    "--signer-socket SOCKET using the record above."
                )
            else:
                if status == "CaughtUp":
                    yield "Selected the received record for shared review."
                else:
                    yield "Shared review is at the newest received record."
                yield from _identity(
                    "Accepted shared record", result["record"], terminal
                )
                yield from _identity("Accepted snapshot", result["state"], terminal)
        case "share" if result["status"] == "PublicationPrepared":
            yield "Prepared a publication for signing."
            yield from _identity(
                "Publication reference", result["publication_reference"], terminal
            )
            yield from terminal.wrap(
                "Give this reference to the signer. Run yeokcham-v2 publish REFERENCE to inspect it."
            )
        case "publish" if result["status"] == "PublicationPreview":
            yield "Prepared publication against its exact base."
            yield from _identity("Based on accepted record", result["basis"], terminal)
            yield from _identity("Projected snapshot", result["state"], terminal)
            yield from _identity("Signing key", result["author_fingerprint"], terminal)
            yield from _identity("Authority epoch", result["epoch"], terminal)
            yield from _render_changes(cast(Fields, result["comparison"]), terminal)
            yield from terminal.wrap(
                "To sign this publication, run yeokcham-v2 publish with the same reference and --signer-socket."
            )
        case "share" | "publish":
            yield "Published for review."
            yield from _identity("Record", result["record"], terminal)
            yield from _identity("Based on accepted record", result["basis"], terminal)
            yield from _identity("State", result["state"], terminal)
            if result.get("offer") is not None:
                label = "Compact offer" if result.get("compact_offer") else "Offer"
                yield from _identity(label, result["offer"], terminal)
                if result.get("compact_offer"):
                    yield "The recipient needs the exact verified publication base."
        case "workflow-accept":
            if result.get("replayed"):
                yield "Replayed acceptance receipt. Working files stay in place."
            else:
                yield "Accepted into shared history. Working files stay in place."
            yield from _identity("Accepted shared record", result["record"], terminal)
            yield from _identity("Accepted snapshot", result["state"], terminal)
        case "auto-saves":
            yield f"Automatic Saves: {_safe(result['status'])} ({_safe(result['detail'])})"
            yield "Start at login: " + ("enabled" if result["enabled"] else "disabled")
            yield from _identity("User service", result["service"], terminal)
        case "backup" if result["status"] == "ArchiveInventory":
            yield from _archive_inventory(result, terminal)
        case "backup" if result["status"] == "StorageReport":
            yield from _storage_report(result, terminal)
        case "backup" if result["status"] == "StorageCleanup":
            changed = cast(list[str], result["objects"])
            action = "Purged" if result["action"] == "purge" else "Quarantined"
            yield f"{action} {len(changed)} of {result['selected']} selected objects."
            free = cast(int, result["available_bytes"])
            yield f"Available on the private Store filesystem: {free:,} bytes."
            for identity in changed:
                yield from _identity("Object", identity, terminal)
            if changed and result["action"] == "quarantine":
                yield "Use backup storage --purge-quarantined OBJECT to free space."
        case "backup" if result["status"] == "ArchiveTracked":
            yield (
                "Recorded archive dependency."
                if result["recorded"]
                else "Archive dependency already recorded."
            )
            yield from _identity("Manifest", result["manifest"], terminal)
            if result["base_manifest"] is not None:
                yield from _identity(
                    "Required full base", result["base_manifest"], terminal
                )
            else:
                yield "This archive has no base dependency."
        case "backup" if result["status"] == "ArchiveRetired":
            yield (
                "Retired backup locally."
                if result["recorded"]
                else "Backup already retired locally."
            )
            yield from _identity("Retired manifest", result["manifest"], terminal)
            for manifest in cast(
                list[str],
                result.get("replacement_manifests", [result["replacement_manifest"]]),
            ):
                yield from _identity("Replacement manifest", manifest, terminal)
            yield "Archive files stay in place."
        case "backup" if result["status"] == "BackupPlan":
            yield f"Planned archive includes {result['save_count']} retained private Saves."
            ranged = bool(result.get("save_range"))
            if ranged:
                yield "Standalone range. Use selective recovery for its Saves."
            yield f"Saves without a recorded verified backup: {result['unprotected']}."
            for row in _rows(result["planned_spaces"]):
                yield from _identity("Space", row["space"], terminal)
                yield f"  {row['count']} Saves, #{row['first']} through #{row['last']}."
            for label, used_key, limit_key in (
                ("Retained Saves", "save_count", "save_limit"),
                ("Store metadata bytes", "metadata_bytes", "metadata_byte_limit"),
                ("Unique objects", "objects", "object_limit"),
                ("Canonical object bytes", "object_bytes", "object_byte_limit"),
                (
                    "Save requests for whole-history recovery",
                    "save_request_count",
                    "save_request_limit",
                ),
            ):
                if ranged and used_key == "save_request_count":
                    continue
                limit = cast(int, result[limit_key])
                used = cast(int | None, result[used_key])
                if used is None:
                    yield from terminal.wrap(
                        f"{label}: limit {limit:,}, usage not verified."
                    )
                else:
                    remaining = (
                        f"{limit - used:,} remaining"
                        if used <= limit
                        else f"{used - limit:,} over"
                    )
                    yield from terminal.wrap(
                        f"{label}: {used:,} of {limit:,} ({remaining})."
                    )
            if cast(int, result["save_request_count"]) > cast(
                int, result["save_request_limit"]
            ):
                yield from terminal.paragraph(
                    "This archive would require selective recovery for individual Saves."
                )
            if result["blocked"] is not None:
                yield from terminal.paragraph(
                    "Backup would be blocked. " + _safe(result["blocked"])
                )
                message = (
                    "Try a smaller Save range. Keep existing archives and check their coverage."
                    if ranged
                    else "Use backup plan --from-save FIRST --through-save LAST to "
                    "check a standalone range. Keep your verified archives."
                )
                yield from terminal.paragraph(message)
            else:
                yield "Run backup create to freeze and verify an archive."
            yield "This preview does not create an archive or cover unsaved edits."
        case "backup" if result["status"] == "Recovered checkout":
            if result.get("replayed"):
                yield "This checkout was already recovered from the archived Save."
            elif result.get("range_archive"):
                yield "Opened the last Save in the archive range in a new checkout."
            else:
                yield "Opened the archived current Save in a new checkout."
            yield from _identity("Checkout", result["path"], terminal)
            yield from _identity(
                "Archived source", result["archive_reference"], terminal
            )
            yield from _identity("Private Save #0", result["reference"], terminal)
            if result.get("archived_shared_record") is not None:
                yield from _identity(
                    "Shared record in the archive",
                    result["archived_shared_record"],
                    terminal,
                )
                yield from terminal.paragraph(
                    "This checkout restores private work only. For team history, recover "
                    "in separate fresh state with the matching peer checkpoint, or clone a trusted invitation."
                )
        case "backup" if result["status"] == "Recovered history":
            yield f"Recovered {len(cast(list[str], result['saves']))} private Saves."
            if result.get("shared_record") is not None:
                yield from _identity(
                    "Recovered shared record", result["shared_record"], terminal
                )
                yield from terminal.paragraph(
                    "Before signing, receive the team's latest trusted invitation and run catch-up. "
                    "Ask publishers to resend outstanding offers. Check each with preview before approving."
                )
            for reference in cast(list[str], result["current"]):
                yield from _identity("Current at backup", reference, terminal)
            yield from terminal.wrap(
                "Open a recovered Save with yeokcham-v2 attach DIRECTORY --from REFERENCE."
            )
            yield from terminal.wrap(
                "Run backup inventory with the same archive and pins to find earlier Saves."
            )
        case "backup" if result["status"] == "BackupStatus":
            if "available_bytes" in result:
                free = cast(int, result["available_bytes"])
                yield f"Available on the private Store filesystem: {free:,} bytes."
            request = cast(Fields | None, result["request"])
            previous = cast(Fields | None, result["latest_verified"])
            if request is None:
                yield "No matching backup request is recorded in this Store."
            else:
                yield f"Backup request #{request['generation']} · {request['state']}"
                yield from _identity(
                    "Request key (--key-hex)", request["key_hex"], terminal
                )
                if request["save"] is not None:
                    yield f"Newest private Save in this request for this Space is #{request['save']}."
                if request["manifest"]:
                    yield from _identity(
                        "Request manifest", request["manifest"], terminal
                    )
                if request["state"] not in ("Verified", "Retired"):
                    yield from terminal.wrap(
                        "Retry backup create with the original archive and recovery key paths and this request key."
                    )
            if result["save"] is not None:
                if result["covering_manifest"]:
                    yield from _identity(
                        f"Recorded backup covering private Save #{result['save']}",
                        result["covering_manifest"],
                        terminal,
                    )
                else:
                    yield f"Private Save #{result['save']} has no verified backup receipt."
                    if previous is not None:
                        yield from _identity(
                            f"Last verified archive includes private Save #{previous['save']}",
                            previous["manifest"],
                            terminal,
                        )
                    if not result.get("new_archive_blocked") and (
                        request is None or request["state"] in ("Verified", "Retired")
                    ):
                        yield "Use backup create with a fresh request key to cover this Save."
            if result.get("new_archive_blocked"):
                yield from terminal.paragraph(_safe(result["new_archive_blocked"]))
                yield from terminal.paragraph(
                    "Plan a standalone range with backup plan --from-save FIRST --through-save LAST."
                )
            if previous is not None:
                yield "Archive availability was last checked when its receipt was recorded."
        case "backup":
            yield _safe(result["status"])
            if result.get("save_range"):
                selection = cast(Fields, result["save_range"])
                yield f"Verified private Saves #{selection['first']} through #{selection['last']}."
                yield from terminal.paragraph(
                    "Keep this archive and its pins with your other verified ranges. "
                    "Recover an exact Save with --save or open this range's last Save with --current."
                )
            for key in (
                "archive",
                "manifest",
                "receipt_key",
                "base_manifest",
                "operation",
                "retained_working_state",
            ):
                if key in result:
                    yield from _identity(
                        key.replace("_", " ").capitalize(), result[key], terminal
                    )
            if "reused_objects" in result:
                yield (
                    f"Stored {result['new_objects']} new objects and reused "
                    f"{result['reused_objects']} from the full archive."
                )
                yield "Keep both archives. Supply the full archive with --base during recovery."
            if (
                result["status"] == "Backed up"
                and result.get("shared_record") is not None
            ):
                yield from _identity(
                    "Archived shared record", result["shared_record"], terminal
                )
                yield from terminal.paragraph(
                    "For whole-history recovery, keep the signed checkpoint from invite "
                    "--record RECORD and its independently stored trust reference."
                )
            for saved in (
                cast(list[str], result.get("saves", []))
                if isinstance(result.get("saves"), list)
                else ()
            ):
                yield from _identity("Reference", saved, terminal)
        case "private":
            yield _safe(result["status"])
            for key, label in (
                ("transfer", "Transfer"),
                ("recipient", "Recipient repository"),
                ("manifest", "Manifest"),
                ("receipt_key", "Sender receipt key"),
                ("origin", "Original Save"),
                ("origin_parent", "Original parent Save number"),
            ):
                if result.get(key) is not None:
                    yield from _identity(label, result[key], terminal)
            if result.get("signed_origin_verified") is False:
                yield "Signed origin statement unavailable. Replay the original transfer to restore it."
        case _:
            for label, value in result.items():
                if value is not None:
                    yield from terminal.wrap(
                        f"{label.replace('_', ' ').capitalize()}: {_safe(value)}"
                    )
    if result.get("reference"):
        yield from _identity("Reference", result["reference"], terminal)
    if result.get("base"):
        yield from _identity("Starting point", result["base"], terminal)
