"""Exercise three boots against one disposable, persistent Btrfs fixture."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.managed_rebind import ReboundRestoreReader, ReboundRestoreStore

SPACE = WorkspaceId(b"B" * 16)
REPOSITORY = RepositoryId(b"c" * 32)


def probe(root: Path, *, change_preimage: bool = False) -> None:
    if (
        not root.is_absolute()
        or not root.is_relative_to("/home")
        or root == Path("/home")
    ):
        raise ValueError("fixture must be a disposable directory below /home")
    marker = root / "boot-phase"
    store = root / "store"
    live, staging = root / "live", root / "staging"
    member = live / "work" / "tracked"
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    space = SPACE.hex()

    def run(*arguments, rc=0):
        child = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "yeokcham",
                "--profile",
                "managed-rebind-restore",
                "--store",
                str(store),
                "--repository",
                REPOSITORY.hex(),
                *map(str, arguments),
            ],
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert child.returncode == rc, (arguments, child.stdout, child.stderr)
        return json.loads(child.stdout or child.stderr)

    if not marker.exists():
        root.mkdir(mode=0o700)
        for directory in (live, staging):
            directory.mkdir(mode=0o700)
        run("init")
        run(
            "attach",
            space,
            "--key",
            "attach",
            "--token",
            space,
            "--parent",
            live,
            "--staging",
            staging,
            "--leaf",
            "work",
        )
        run("rebind-enroll", space)
        member.write_bytes(b"original acknowledged bytes")
        before = run("save", space, "--key", "before")
        member.write_bytes(b"later acknowledged bytes")
        later = run("save", space, "--key", "later")
        obsolete = run(
            "restore-plan", space, "--key", "obsolete", "--save", before["save"]
        )
        marker.write_text(
            json.dumps(
                {
                    "phase": 1,
                    "boot": boot,
                    "before": before,
                    "later": later,
                    "plan": obsolete,
                }
            )
        )
        print("FIRST_GUEST_BOOT_OK", boot, flush=True)
        return

    previous = json.loads(marker.read_text())
    assert previous["boot"] != boot, (previous["boot"], boot)
    assert run("rebind-status", space)["placement"] == "RecoveryRequired"
    if previous["phase"] == 1:
        assert (
            run("save", space, "--key", "stale-save", rc=1)["code"]
            == "RecoveryRequired"
        )
        plan = run("rebind-plan", space, "--key", "after-reboot")
        assert plan["generation"] == 1
        run(
            "rebind-confirm",
            space,
            "--key",
            "after-reboot",
            "--confirm",
            plan["confirm"],
        )
        pending = run(
            "restore",
            space,
            "--key",
            "obsolete",
            "--confirm",
            previous["plan"]["confirm"],
            rc=1,
        )
        assert pending["code"] == "Stale"
        assert member.read_bytes() == b"later acknowledged bytes"
        target = previous["before"]["save"]
        fresh = run("restore-plan", space, "--key", "restore", "--save", target)
        done = run("restore", space, "--key", "restore", "--confirm", fresh["confirm"])
        assert done["status"] == "Done"
        assert (
            run("restore", space, "--key", "restore", "--confirm", fresh["confirm"])
            == done
        )
        assert member.read_bytes() == b"original acknowledged bytes"
        assert run("history", space)["cursor"] == target

        run(
            "restore-plan",
            space,
            "--key",
            "prepared",
            "--save",
            previous["later"]["save"],
        )
        with (
            ReboundRestoreReader.open(store, REPOSITORY) as reader,
            ReboundRestoreStore.open(store, REPOSITORY) as writer,
        ):
            planned = reader.inspect_staged(SPACE, b"prepared")
            assert planned is not None
            writer.prepare_restore(
                SPACE, key=b"prepared", expected_serial=0, plan=planned.identity
            )
        marker.write_text(
            json.dumps(
                {
                    "phase": 2,
                    "boot": boot,
                    "done": done,
                    "confirm": fresh["confirm"],
                }
            )
        )
        print(
            "SECOND_GUEST_BOOT_RESTORE_DONE", previous["boot"], boot, done, flush=True
        )
        return

    assert previous["phase"] == 2
    prepared = run("restore-status", space, "--key", "prepared")
    assert prepared["status"] == "prepared"
    refused = run("rebind-plan", space, "--key", "blocked-by-prepared", rc=1)
    assert "Prepared restore" in refused["error"], refused
    assert (
        run("restore", space, "--key", "restore", "--confirm", previous["confirm"])
        == previous["done"]
    )
    assert member.read_bytes() == b"original acknowledged bytes"
    print(
        "THIRD_GUEST_BOOT_PREPARED_FENCED", previous["boot"], boot, refused, flush=True
    )
    slot = store / "staging" / "restore" / prepared["operation"] / "0" / "0"
    assert slot.read_bytes() == b"later acknowledged bytes"
    args = (
        "restore-cancel",
        space,
        "--key",
        "prepared",
        "--serial",
        prepared["serial"],
    )
    if change_preimage:
        new = member.with_name("unexpected")
        new.write_bytes(b"work added after reboot")
        paused = run(*args, rc=1)
        assert paused["status"] == "paused"
        assert new.read_bytes() == b"work added after reboot"
        assert slot.read_bytes() == b"later acknowledged bytes"
        assert (
            run("rebind-plan", space, "--key", "still-owned", rc=1)["code"]
            == "Busy"
        )
        print("THIRD_GUEST_BOOT_CHANGED_PREIMAGE_PRESERVED", paused, flush=True)
        return
    cancelled = run(*args)
    assert cancelled["status"] == "cancelled"
    assert run(*args) == cancelled
    assert member.read_bytes() == b"original acknowledged bytes"
    assert slot.read_bytes() == b"later acknowledged bytes"
    plan = run("rebind-plan", space, "--key", "after-cancellation")
    assert plan["generation"] == 2
    run(
        "rebind-confirm",
        space,
        "--key",
        "after-cancellation",
        "--confirm",
        plan["confirm"],
    )
    assert run("rebind-status", space)["placement"] == "MatchingDestination"
    print("THIRD_GUEST_BOOT_PREPARED_CANCELLED", cancelled, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--change-preimage", action="store_true")
    args = parser.parse_args()
    probe(args.fixture, change_preimage=args.change_preimage)
