"""Exercise an exact local handoff between independently attached CLI users."""

import json
import os
import select
import signal
import subprocess
import sys
from pathlib import Path

from test_local_cli import cmd


def _participant(store, work, space, role):
    (work / "answer").write_bytes(f"{role}: complete\n".encode())
    (work / "run").write_bytes(b"#!/bin/sh\ncat answer\n")
    (work / "run").chmod(0o755)
    os.symlink("answer", work / "current")
    key = "handoff\N{SNOWMAN}"
    saved = cmd(store, "save", space, "--key", key)
    if role == "B":
        (work / "answer").write_bytes(b"B: unpublished continuation\n")
        (work / "scratch").write_bytes(b"unfinished work\n")
    print(json.dumps({"save": saved, "key_hex": key.encode().hex()}), flush=True)
    if role == "B":
        signal.pause()


def _receive(process):
    assert process.stdout is not None
    assert select.select([process.stdout], [], [], 90)[0], "participant timed out"
    line = process.stdout.readline()
    assert line, f"participant exited before acknowledgement ({process.poll()})"
    return json.loads(line)


def test_three_space_cli_handoff_after_participant_is_killed(tmp_path):
    store = tmp_path / "private"
    parent, stage, exports = (tmp_path / name for name in ("work", "stage", "out"))
    for path in (parent, stage, exports):
        path.mkdir(mode=0o700)
    cmd(store, "init")
    spaces = {role: (role.encode() * 16).hex() for role in "ABC"}
    seeds = {}
    for role, space in spaces.items():
        cmd(
            store,
            "attach",
            space,
            "--parent",
            str(parent),
            "--staging",
            str(stage),
            "--leaf",
            role,
            "--key",
            "attach",
            "--token",
            space,
        )
        (parent / role / "answer").write_bytes(b"start\n")
        seeds[role] = cmd(store, "save", space, "--key", "seed")

    processes = {}
    receipts = {}
    try:
        for role in "BAC":
            processes[role] = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    __file__,
                    str(store),
                    str(parent / role),
                    spaces[role],
                    role,
                ],
                stdout=subprocess.PIPE,
                text=True,
            )
            if role == "B":
                receipts[role] = _receive(processes[role])
                processes[role].kill()
                assert processes[role].wait(timeout=15) == -signal.SIGKILL
        for role in "AC":
            receipts[role] = _receive(processes[role])
            assert processes[role].wait(timeout=15) == 0
    finally:
        for process in processes.values():
            if process.poll() is None:
                process.kill()
                process.wait(timeout=15)
            assert process.stdout is not None
            process.stdout.close()

    assert [row["space"] for row in cmd(store, "space-list")["spaces"]] == list(
        spaces.values()
    )
    b = spaces["B"]
    handoff = receipts["B"]["save"]
    assert cmd(store, "save", b, "--key-hex", receipts["B"]["key_hex"]) == handoff
    later = cmd(store, "save", b, "--key", "capture after interruption")
    assert later["save"] != handoff["save"] and later["state"] != handoff["state"]
    changed = cmd(
        store,
        "diff",
        b,
        "--from-save",
        str(handoff["save"]),
        "--to-save",
        str(later["save"]),
    )
    assert [entry["path"] for entry in changed["changes"]] == ["answer", "scratch"]
    a = receipts["A"]["save"]
    across = cmd(
        store,
        "diff",
        spaces["A"],
        "--from-save",
        str(a["save"]),
        "--to-space",
        b,
        "--to-save",
        str(handoff["save"]),
    )
    assert across["from"]["state"] == a["state"]
    assert across["to"]["state"] == handoff["state"]
    assert [entry["path"] for entry in across["changes"]] == ["answer"]
    dest = exports / "handoff"
    plan = cmd(
        store,
        "copy-out-plan",
        b,
        "--save",
        str(handoff["save"]),
        "--destination",
        str(dest),
        "--key",
        "exact handoff",
    )
    options = (b, "--plan", plan["plan"], "--key", "exact handoff")
    result = cmd(store, "copy-out", *options)
    assert result["status"] == "Done" and result["save"] == handoff["save"]
    assert cmd(store, "copy-out", *options) == result
    assert sorted(path.name for path in dest.iterdir()) == ["answer", "current", "run"]
    assert (dest / "answer").read_bytes() == b"B: complete\n"
    assert os.readlink(dest / "current") == "answer"
    assert (dest / "run").stat().st_mode & 0o111
    assert (parent / "B" / "scratch").read_bytes() == b"unfinished work\n"

    for role, space in spaces.items():
        acknowledged = receipts[role]["save"]
        history = cmd(store, "history", space)
        assert [row["save"] for row in history["saves"]] == [
            seeds[role]["save"],
            acknowledged["save"],
            *([later["save"]] if role == "B" else []),
        ]
        expected = later if role == "B" else acknowledged
        assert cmd(store, "status", space)["cursor"] == {
            "save": expected["save"],
            "state": expected["state"],
        }


if __name__ == "__main__":
    _participant(Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:])
