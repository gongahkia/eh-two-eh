"""Stable JSON and terminal rendering for the shared CLI operations."""

import argparse
import json
import shlex
import sys
from collections.abc import Iterator
from typing import Never, cast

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


def _status(result: Fields) -> Iterator[str]:
    attached = cast(Fields, result["attachment"])
    yield f"Space {result['space']}"
    if attached["path"]:
        yield _safe(attached["path"])
    cursor = cast(Fields | None, result["cursor"])
    yield (
        "Saved: —" if cursor is None else f"Saved: #{cursor['save']}  {cursor['state']}"
    )
    pending = result["pending_saves"]
    if pending:
        yield f"Pending: {pending} Save request(s) for the current history position"
    managed = cast(Fields | None, result["managed"])
    if managed:
        yield f"Automatic Saves: {_safe(managed['status']).lower()}"
        if managed.get("failure"):
            yield "Blocked: " + _safe(managed["failure"])
    accepted = cast(Fields | None, result["accepted"])
    if accepted:
        yield f"Accepted: {accepted['record']}"
        if len(cast(list[str], accepted["heads"])) > 1:
            yield "Shared history has multiple accepted heads. See workflow-status."
    else:
        yield "Accepted: —"
    if attached["path"] and attached["placement"] != "MatchingDestination":
        yield f"Blocked: {attached['placement']}. See rebind-status."
    restore = cast(Fields | None, result["restore"])
    if restore:
        yield f"Restore #{restore['target_save']}: {restore['phase']}"
        if restore["reason"]:
            yield f"Blocked: {_safe(restore['reason'])}"
        yield f"Inspect with restore-status --key-hex {restore['key_hex']}"
    yield "Working files can change after the last Save or check."


def _diff(result: Fields) -> Iterator[str]:
    left, right = (cast(Fields, result[side]) for side in ("from", "to"))
    yield f"Save #{left['save']} → #{right['save']}"
    changes = _rows(result["changes"])
    if not changes:
        yield "No changes."
    for change in changes:
        yield f"{change['change']}  {_safe(change['path'])}"
        if change.get("patch"):
            for line in cast(list[str], change["patch"]):
                yield line.rstrip("\n")
                if not line.endswith("\n"):
                    yield "\\ No newline at end of file"
        else:
            for side in ("before", "after"):
                item = cast(Fields | None, change[side])
                if item is not None:
                    kind = item["mode"] or item["kind"]
                    yield f"  {side:<6} {kind} {item['content'] or ''}".rstrip()
    if result["next_after_path_hex"]:
        yield f"Next page: --after-path-hex {result['next_after_path_hex']}"


def _restore_preview(result: Fields, space: str) -> Iterator[str]:
    yield f"Restore Save #{result['target']} preview"
    if result["actions"]:
        for row in _rows(result["actions"]):
            yield f"  {row['kind']:<12} {_safe(row['path'])}"
    else:
        yield "No path changes."
    yield f"Working State kept: {result['retained_working_state']}"
    yield f"Restore operation: {result['operation']}"
    yield "To apply the preview, run:"
    yield shlex.join(
        [
            "yeokcham-v2",
            "restore",
            "--space",
            space,
            "--key-hex",
            str(result["key_hex"]),
            "--confirm",
            str(result["confirm"]),
        ]
    )


def human(command: str, result: Fields, space: str) -> Iterator[str]:
    match command:
        case "status":
            yield from _status(result)
        case "history":
            yield f"Save history for Space {space}"
            yield "Save  Parent  State"
            for row in _rows(result["saves"]):
                sequence = row["save"]
                marker = "*" if sequence == result["cursor"] else " "
                parent = "—" if row["parent"] is None else str(row["parent"])
                yield f"{marker}{sequence!s:<5} {parent:<6} {row['state']}"
            if not result["saves"]:
                yield "No Saves yet."
        case "diff":
            yield from _diff(result)
        case "restore-plan":
            yield from _restore_preview(result, space)
        case "save" | "init" | "attach" | "clone":
            yield f"{result['status']}: Save #{result['save']}"
            yield str(result["state"])
            if result.get("path"):
                yield _safe(result["path"])
        case "backup":
            yield _safe(result["status"])
            for key in (
                "archive",
                "manifest",
                "receipt_key",
                "operation",
                "retained_working_state",
            ):
                if key in result:
                    yield f"{key.replace('_', ' ').capitalize()}: {_safe(result[key])}"
            for saved in (
                cast(list[str], result.get("saves", []))
                if isinstance(result.get("saves"), list)
                else ()
            ):
                yield f"Reference: {saved}"
        case _:
            for label, value in result.items():
                if value is not None:
                    yield f"{label.replace('_', ' ').capitalize()}: {_safe(value)}"
    if result.get("reference"):
        yield f"Reference: {result['reference']}"
    if result.get("base"):
        yield f"Starting point: {result['base']}"
