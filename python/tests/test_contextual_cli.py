"""Exercise workspace discovery and the everyday CLI with closed stdin."""

import json
import os
import shutil
import subprocess
import sys


def invoke(path, state, *arguments, code=0):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "yeokcham", *arguments],
        cwd=path,
        env={
            **os.environ,
            "XDG_STATE_HOME": str(state),
            "COLUMNS": "80",
            "NO_COLOR": "1",
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == code, (result.stdout, result.stderr)
    return result


def result(path, state, *arguments):
    output = invoke(path, state, *arguments, "--json")
    envelope = json.loads(output.stdout)
    assert envelope["version"] == 1 and envelope["outcome"] == "ok"
    return envelope["result"]


def project(tmp_path):
    parent = tmp_path / "projects"
    parent.mkdir(mode=0o700)
    work = parent / "work"
    work.mkdir()
    nested = work / "nested"
    nested.mkdir()
    (work / "story").write_text("first\n")
    return work, nested, tmp_path / "xdg"


def test_everyday_commands_and_exact_confirmation_from_child(tmp_path):
    work, nested, state = project(tmp_path)
    initial = result(nested, state, "init", "..")
    assert initial["save"] == 0
    assert result(work, state, "init") == initial
    assert result(nested, state, "status")["space"] == initial["space"]
    (work / "story").write_text("second\n")
    saved = result(nested, state, "save", "--key", "second")
    assert saved["save"] == 1
    assert result(nested, state, "save", "--key", "second") == saved
    history = result(nested, state, "history", "--space", initial["space"])
    assert [item["save"] for item in history["saves"]] == [0, 1]
    assert [
        item["path"] for item in result(nested, state, "diff", "0", "1")["changes"]
    ] == ["story"]
    preview = result(nested, state, "restore", "0", "--key", "back")
    assert (work / "story").read_text() == "second\n"
    args = ("restore", "--key", "back", "--confirm", preview["confirm"])
    done = result(nested, state, *args)
    assert done["status"] == "Done"
    assert result(nested, state, *args) == done
    assert (work / "story").read_text() == "first\n"


def test_discovery_refuses_copied_workspace_marker(tmp_path):
    work, nested, state = project(tmp_path)
    result(nested, state, "init", "..")
    foreign = work.with_name("foreign")
    shutil.copytree(work, foreign)
    denied = invoke(foreign, state, "save", code=1)
    assert b"does not own this directory" in denied.stderr
    work.rename(work.with_name("original"))
    foreign.rename(work)
    denied = invoke(work, state, "save", code=1)
    assert b"ForeignOrSubstituted" in denied.stderr


def test_human_diff_preview_and_versioned_refusals(tmp_path):
    work, nested, state = project(tmp_path)
    (work / "binary").write_bytes(b"\x00old")
    invoke(nested, state, "init", "..")
    (work / "story").write_text("second\n")
    (work / "binary").write_bytes(b"\x00new")
    result(nested, state, "save", "--key", "second")
    status = invoke(nested, state, "status").stdout.decode()
    assert "Saved: #1" in status and "Accepted: —" in status
    diff = invoke(nested, state, "diff", "0", "1").stdout.decode()
    structured = result(nested, state, "diff", "0", "1")
    binary, text = structured["changes"]
    assert binary["patch"] is None and binary["before"]["content"] in diff
    assert "-first\n+second\n" in diff and "+second\n" in text["patch"]
    (work / "story").write_text("unsaved\n")
    preview = invoke(nested, state, "restore", "0", "--key", "preview").stdout.decode()
    assert "exchange" in preview and "Working State kept:" in preview
    assert (work / "story").read_text() == "unsaved\n"
    error = invoke(nested, state, "--json", "restore", code=2)
    assert json.loads(error.stderr)["code"] == "InvalidArguments"
    error = invoke(nested, state, "--json", "diff", "0", "99", code=1)
    assert json.loads(error.stderr)["outcome"] == "error"
