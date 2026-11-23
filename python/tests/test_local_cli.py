"""Exercise the installed entry points against disposable local repositories."""

import json
import subprocess
import sys

from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.copy_out_recovery_store import CopyOutRecoveryStore
from yeokcham.identities import RepositoryId, WorkspaceId

REPO = RepositoryId(b"r" * 32)
SPACE = WorkspaceId(b"w" * 16)


def cmd(path, *arguments, fail=None):
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "yeokcham",
            "--store",
            str(path),
            "--repository",
            REPO.hex(),
            *arguments,
        ],
        capture_output=True,
        check=False,
        timeout=60,
    )
    if fail is not None:
        assert result.returncode == 1, (result.stdout, result.stderr)
        assert fail in json.loads(result.stderr)["error"]
        return None
    assert result.returncode == 0, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def setup(root):
    private, parent, staging, exports = (
        root / name for name in ("meta", "live", "stage", "out")
    )
    for directory in (parent, staging, exports):
        directory.mkdir(mode=0o700)
    assert cmd(private, "init")["status"] == "Initialized"
    attached = cmd(
        private,
        "attach",
        SPACE.hex(),
        "--parent",
        str(parent),
        "--staging",
        str(staging),
        "--leaf",
        "work",
        "--key",
        "attach",
        "--token",
        "74" * 16,
    )
    assert attached["status"] == "Attached"
    return private, parent / "work", exports


def test_cli_save_history_restore_copy_out_and_exact_replay(tmp_path):
    private, work, exports = setup(tmp_path)
    (work / "f").write_bytes(b"first Save")
    first = cmd(private, "save", SPACE.hex(), "--key", "first")
    (work / "f").write_bytes(b"second Save")
    second = cmd(private, "save", SPACE.hex(), "--key", "second")
    assert cmd(private, "save", SPACE.hex(), "--key", "first") == first
    assert first["state"] != second["state"]
    history = cmd(private, "history", SPACE.hex())
    assert [item["save"] for item in history["saves"]] == [
        first["save"],
        second["save"],
    ]
    assert history["saves"][1]["parent"] == first["save"]
    assert history["cursor"] == second["save"]

    preview = cmd(
        private,
        "restore-plan",
        SPACE.hex(),
        "--key",
        "go back",
        "--save",
        str(first["save"]),
    )
    assert preview["actions"] == [{"path": "f", "kind": "exchange"}]
    command = ("restore", SPACE.hex(), "--key", "go back", "--confirm")
    cmd(private, *command, "ff" * 32, fail="exact staged plan")
    assert (work / "f").read_bytes() == b"second Save"
    done = cmd(private, *command, preview["confirm"])
    assert done["status"] == "Done"
    assert cmd(private, *command, preview["confirm"]) == done
    assert (work / "f").read_bytes() == b"first Save"

    dest = exports / "older"
    planned = cmd(
        private,
        "copy-out-plan",
        SPACE.hex(),
        "--key",
        "copy",
        "--save",
        str(second["save"]),
        "--destination",
        str(dest),
    )
    assert not dest.exists()
    assert (
        cmd(private, "copy-out-status", SPACE.hex(), "--key", "copy")["status"]
        == "Planned"
    )
    copy = ("copy-out", SPACE.hex(), "--key", "copy", "--plan", planned["plan"])
    copied = cmd(private, *copy)
    assert copied["status"] == "Done" and copied["cleanup"] == "complete"
    assert copied["save"] == second["save"]
    assert (dest / "f").read_bytes() == b"second Save"
    assert not (dest / ".yeokcham-v2").exists()
    assert (
        cmd(private, "copy-out-status", SPACE.hex(), "--key", "copy")["cleanup"]
        == "complete"
    )
    dest.rename(exports / "relocated later")
    assert cmd(private, *copy) == copied
    assert cmd(private, "history", SPACE.hex())["cursor"] == first["save"]


def test_cli_recovery_confirmation_and_occupied_directory_refusal(tmp_path):
    private, work, exports = setup(tmp_path)
    (work / "a").write_bytes(b"bytes to copy")
    save = cmd(private, "save", SPACE.hex(), "--key", "first")
    dest = exports / "result"
    dest.mkdir()
    request = (
        "copy-out-plan",
        SPACE.hex(),
        "--key",
        "copy",
        "--save",
        str(save["save"]),
        "--destination",
        str(dest),
    )
    cmd(private, *request, fail="DestinationExists")
    assert list(dest.iterdir()) == []
    dest.rmdir()
    plan = cmd(private, *request)["plan"]
    with CopyOutRecoveryStore.open(private, REPO) as store:
        identity = CopyOutPlanId.from_hex(plan)
        store.stage_copy_out(SPACE, key=b"copy", plan=identity)
        store.prepare_copy_out(SPACE, key=b"copy", plan=identity)
        store.begin_copy_out(SPACE, key=b"copy", plan=identity)
    dest.mkdir()
    (dest / "foreign").write_bytes(b"keep")
    cmd(
        private,
        "copy-out",
        SPACE.hex(),
        "--key",
        "copy",
        "--plan",
        plan,
        fail="explicit Recovery",
    )
    assert (dest / "foreign").read_bytes() == b"keep"
    dest.rename(exports / "foreign")
    common = (SPACE.hex(), "--key", "copy", "--plan", plan)
    intent = cmd(private, "copy-out-recovery-plan", *common)
    assert intent["mode"] == "stage" and not dest.exists()
    cmd(
        private,
        "copy-out-recover",
        *common,
        "--confirm",
        "ff" * 32,
        fail="latest exact intent",
    )
    assert not dest.exists()
    assert (
        cmd(private, "copy-out-recover", *common, "--confirm", intent["confirm"])[
            "status"
        ]
        == "Done"
    )
    assert cmd(private, "copy-out-cleanup", *common)["cleanup"] == "complete"
    assert (dest / "a").read_bytes() == b"bytes to copy"
    assert (exports / "foreign" / "foreign").read_bytes() == b"keep"
