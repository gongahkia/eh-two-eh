"""Check the contextual read parser against the full CLI grammar."""

import pytest
from yeokcham.cli import _parse, _parser


@pytest.mark.parametrize(
    "arguments",
    [
        ["--json", "status", "--recorded", "--space", "ab" * 16],
        ["status", "--json", "--recorded"],
        ["history", "--after", "-1", "--limit", "50", "--json"],
        ["history-verify", "--after", "0", "--json"],
        ["space-list", "--after", "ab" * 16, "--json"],
        ["diff", "0", "1", "--after-path-hex", "61", "--json"],
    ],
)
def test_contextual_read_arguments_match_full_parser(arguments):
    full = _parser(explicit=False, json_errors=True, expanded=False)
    expected = full.parse_args(arguments)
    actual = _parse(arguments, versioned=True, explicit=False)
    assert vars(actual) == vars(expected) | {
        "requested_command": expected.command,
        "detailed": True,
        "human_output": False,
    }


@pytest.mark.parametrize(
    "arguments",
    [
        ["status", "--help"],
        ["status", "--unknown"],
        ["status", "--json", "--space", "invalid"],
        ["history", "--json", "--limit"],
        ["diff", "--json", "invalid"],
    ],
)
def test_contextual_read_errors_and_help_match_full_parser(arguments, capsys):
    versioned = "--json" in arguments
    full = _parser(explicit=False, json_errors=versioned, expanded=False)
    with pytest.raises(SystemExit) as expected:
        full.parse_args(arguments)
    output = capsys.readouterr()
    with pytest.raises(SystemExit) as actual:
        _parse(arguments, versioned=versioned, explicit=False)
    assert actual.value.code == expected.value.code
    assert capsys.readouterr() == output
