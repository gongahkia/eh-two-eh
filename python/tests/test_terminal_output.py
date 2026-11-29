"""Check width-aware presentation independently of the structured CLI."""

import shlex

from yeokcham.cli_output import human
from yeokcham.terminal import Terminal, cells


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


def test_restore_confirmation_still_copies_as_one_command():
    result = {
        "target": 0,
        "actions": [{"kind": "exchange", "path": "path/" + "駅" * 28}],
        "retained_working_state": "a" * 64,
        "operation": "b" * 32,
        "confirm": "c" * 64,
        "key_hex": "d" * 32,
    }
    output = list(human("restore-plan", result, "1" * 32, Terminal(80)))
    assert all(cells(line) <= 80 for line in output)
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
