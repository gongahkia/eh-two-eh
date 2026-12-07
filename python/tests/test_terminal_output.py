"""Check width-aware presentation independently of the structured CLI."""

import shlex
import time

from yeokcham.cli_output import human
from yeokcham.terminal import Terminal, cells


def test_status_distinguishes_check_age_from_login_service_state(monkeypatch):
    now = 720 * 1_000_000_000
    monkeypatch.setattr(time, "time_ns", lambda: now)
    managed = {
        "status": "Checked",
        "last_save": 3,
        "checked_ns": 0,
        "failure": None,
    }
    result = {
        "space": "a" * 32,
        "attachment": {"path": "/home/example", "placement": "MatchingDestination"},
        "cursor": {"save": 3, "state": "b" * 64},
        "working_state": "modified",
        "restore": None,
        "managed": managed,
        "pending_saves": 0,
        "accepted": None,
        "login_service_state": "inactive",
    }
    output = list(human("status", result, "", Terminal(80)))
    assert output[0] == "You have unsaved changes since private Save #3."
    assert "Automatic Saves login service: inactive" in output
    assert "Last automatic check matched private Save #3 (12 minutes ago)." in output

    result["login_service_state"] = "active"
    managed.update(status="Blocked", checked_ns=now, failure="Could not read a file.")
    output = list(human("status", result, "", Terminal(80)))
    assert output[0].startswith("Automatic Saves blocked.")
    assert "Automatic Saves login service: active" in output
    assert "Last automatic check was blocked (just now)." in output
    assert "Last successful automatic check matched private Save #3." in output


def test_history_draws_both_children_and_flags_the_current_save():
    result = {
        "cursor": 2,
        "saves": [
            {"save": 0, "parent": None, "state": "a" * 64},
            {"save": 1, "parent": 0, "state": "b" * 64},
            {"save": 2, "parent": 0, "state": "c" * 64},
        ],
        "reference": "yc2:" + "d" * 165,
    }
    output = list(human("history", result, "1" * 32, Terminal(48)))
    assert "|> #2 <- #0  cccccccccccc  current" in output
    assert "|  o  #1 <- #0  bbbbbbbbbbbb" in output
    assert "+--/" in output
    assert "o  #0  aaaaaaaaaaaa" in output
    assert output[-2:] == ["Reference:", result["reference"]]
    assert all(cells(line) <= 48 for line in output[:-1])

    pennant = "\x1b[33m▐\x1b[0m\x1b[36m▀▀▘\x1b[0m"
    colored = list(human("history", result, "1" * 32, Terminal(48, color=True)))
    assert f"{pennant} #2 ← #0  cccccccccccc \x1b[36m current\x1b[0m" in colored
    assert "│   ○ #1 ← #0  bbbbbbbbbbbb" in colored
    assert "\x1b[2m├───╯\x1b[0m" in colored
    assert "○    #0  aaaaaaaaaaaa" in colored

    narrow = list(human("history", result, "1" * 32, Terminal(23, color=True)))
    assert any(line.startswith(f"{pennant} #2 ← #0") for line in narrow)
    assert any(line.startswith("○    #1 ← #0") for line in narrow)

    ascii_only = list(human("history", result, "1" * 32, Terminal(48, True, False)))
    assert "\x1b[1;36m|> #2 <- #0  cccccccccccc  current\x1b[0m" in ascii_only
    assert all(line.isascii() for line in ascii_only)

    page = result | {"saves": [{"save": 1, "parent": 0, "state": "b" * 64}]}
    assert "|> #2  current (outside this page)" in list(
        human("history", page, "1" * 32, Terminal(48))
    )
    assert f"{pennant} #2 \x1b[36m current\x1b[0m (outside this page)" in list(
        human("history", page, "1" * 32, Terminal(48, color=True))
    )


def test_space_list_keeps_ids_and_recorded_paths_copyable():
    identity = "a" * 32
    detached = "b" * 32
    path = "/home/person/project with spaces"
    output = list(
        human(
            "space-list",
            {
                "spaces": [
                    {"space": identity, "cursor": 0, "recorded_path": path},
                    {"space": detached, "cursor": None, "recorded_path": None},
                ],
                "next_after": detached,
            },
            "",
            Terminal(32),
        )
    )
    assert output == [
        "Space:",
        identity,
        "Recorded checkout:",
        path,
        "Current private Save #0.",
        "Space:",
        detached,
        "Detached Space.",
        "Next page (--after):",
        detached,
    ]


def test_restore_confirmation_still_copies_as_one_command():
    result = {
        "target": 0,
        "actions": [
            {"kind": "exchange", "path": "path/" + "駅" * 28},
            {"kind": "install", "path": "checklist"},
            {"kind": "retain", "path": "new note"},
        ],
        "retained_working_state": "a" * 64,
        "operation": "b" * 32,
        "confirm": "c" * 64,
        "key_hex": "d" * 32,
    }
    output = list(human("restore-plan", result, "1" * 32, Terminal(80)))
    assert all(cells(line) <= 80 for line in output)
    assert (output[1] + output[2].removeprefix("  ")).endswith(
        "with its version from Save #0."
    )
    assert "  Would add checklist from Save #0." in output
    assert "  Would remove new note from working files." in output
    command = output[output.index("To apply the preview, run:") + 1 :]
    fold = "".join(line.removesuffix("\\") for line in command)
    assert len(command) > 1
    assert shlex.split(fold) == [
        "yeokcham-v2",
        "restore",
        "--space",
        "1" * 32,
        "--key-hex",
        "d" * 32,
        "--confirm",
        "c" * 64,
    ]


def test_wrap_preserves_wide_characters_and_combining_marks():
    assert list(Terminal(4).wrap("a語e\u0301語")) == ["a語e\u0301", "語"]


def test_paragraph_wraps_at_words_without_changing_diff_wrapping():
    terminal = Terminal(13)
    assert list(terminal.paragraph("Check the signed invitation.")) == [
        "Check the",
        "signed",
        "invitation.",
    ]
    assert list(terminal.wrap("Check the signed invitation.")) == [
        "Check the sig",
        "ned invitatio",
        "n.",
    ]


def test_diff_distinguishes_equal_save_numbers_in_two_spaces():
    left, right = "a" * 32, "b" * 32
    output = list(
        human(
            "diff",
            {
                "from": {"save": 1, "space": left},
                "to": {"save": 1, "space": right},
                "changes": [],
                "next_after_path_hex": None,
            },
            "",
            Terminal(80),
        )
    )
    assert output[:2] == [
        f"From Save #1 in Space {left}",
        f"To Save #1 in Space {right}",
    ]


def test_duplicate_block_stays_visible_with_its_original_indentation():
    from difflib import unified_diff

    from yeokcham.diff_presentation import render_patch

    before = [
        "def rebuild():\n",
        "    if skipped:\n",
        "        audit()\n",
        "        write()\n",
        "    else:\n",
        "        audit()\n",
        "        write()\n",
        "    finish()\n",
    ]
    after = [
        "def rebuild():\n",
        "    audit()\n",
        "    write()\n",
        "    finish()\n",
    ]
    patch = list(unified_diff(before, after))[2:]
    output = list(render_patch(patch, Terminal(60)))
    assert output.count("-~         audit()") == 1
    assert output.count("-        audit()") == 1
    assert output.count("+~     audit()") == 1
    assert "-    if skipped:" in output
    assert "-    else:" in output
    assert "\x1b" not in "\n".join(output)


def test_diff_adapts_its_gutter_and_colours_to_the_terminal():
    from yeokcham.diff_presentation import render_patch

    patch = ["@@ -13,2 +21,2 @@\n", "-first\n", "+second\n", " " + "語" * 40]
    wide = list(render_patch(patch, Terminal(104, color=True)))
    assert "\x1b[31m13    | -first\x1b[0m" in wide
    assert "\x1b[32m   21 | +second\x1b[0m" in wide
    narrow = list(render_patch(patch, Terminal(38)))
    assert narrow[1:3] == ["-first", "+second"]
    assert any(line.startswith("> ") for line in narrow)
    assert narrow[-1] == "\\ No newline at end of file"
    assert all(cells(line) <= 38 for line in narrow)


def test_selection_conflicts_display_safe_filenames_and_preserve_exact_ids():
    result = {
        "status": "Conflicted",
        "reason": "content-or-structure",
        "selected": ["a" * 64],
        "conflicts": [[b"assets".hex(), b"two words".hex()], [b"unsafe\x1bname".hex()]],
    }
    lines = list(human("workflow-status", result, "", Terminal(80)))
    assert lines[0] == "Selected revisions conflict and cannot be accepted together."
    assert "Run yeokcham-v2 preview RECORD for each revision" in " ".join(lines)
    assert "content-or-structure" not in lines
    assert "a" * 64 in " ".join(lines)
    assert "Conflict  assets/two words" in lines
    assert "Conflict  unsafe\\x1bname" in lines
