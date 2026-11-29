"""Recover encrypted CLI backups in a guest without source stores or signers."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path


def probe(scratch, fixture):
    working = scratch / "projects"
    working.mkdir(mode=0o700)
    cases = json.loads((fixture / "receipt-pins.json").read_text())

    for index, case in enumerate(cases):
        archive = fixture / str(index) / "archive"
        key = fixture / str(index) / "offline/key"
        state_home = scratch / f"state-{index}"
        env = {**os.environ, "XDG_STATE_HOME": str(state_home)}
        assert not state_home.exists()

        def cli(*args, cwd=working, env=env):
            run = subprocess.run(
                [sys.executable, "-B", "-m", "yeokcham", "--json", *map(str, args)],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                check=False,
                capture_output=True,
                timeout=45,
            )
            assert run.returncode == 0, run.stderr.decode()
            value = json.loads(run.stdout)
            assert value["version"] == 1 and value["outcome"] == "ok"
            return value["result"]

        pins = (
            "--receipt-key",
            case["receipt_key"],
            "--manifest",
            case["manifest"],
            "--recovery-key",
            key,
        )
        args = ()
        if "operation" in case:
            args = ("--operation", case["operation"], "--state", case["state"])
        recovered = cli("backup", "recover", archive, *pins, *args)
        assert cli("backup", "recover", archive, *pins, *args) == recovered
        reference = recovered["reference"] if args else case["reference"]
        if not args:
            assert reference in recovered["saves"]
        destination = working / f"recovery-{index}"
        attached = cli("attach", destination, "--from", reference)
        assert cli("status", cwd=destination)["cursor"]["state"] == attached["state"]
        digest = hashlib.sha256((destination / case["path"]).read_bytes()).hexdigest()
        assert digest == case["content_sha256"]
        print(
            json.dumps(
                {
                    "event": "guest-archive-recovered",
                    "state": attached["state"],
                    "content_sha256": digest,
                    "displaced_state": bool(args),
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    probe(Path(sys.argv[1]), Path(sys.argv[2]))
