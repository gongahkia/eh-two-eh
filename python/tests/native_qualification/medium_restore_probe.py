"""Qualify one in-place delta in a 10,000-file, 100 MiB Btrfs Space."""

import json
import signal
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from yeokcham import content
from yeokcham.identities import SnapshotId
from yeokcham.managed_rebind import ReboundRestoreStore

WORKER = """
import os, signal, sys
from pathlib import Path
from yeokcham.cli import _restore
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.managed_rebind import ReboundRestoreReader, ReboundRestoreStore
from yeokcham.restore_staged_plan import StagedPlanId
path, repository, space, plan = sys.argv[1:]
repository = RepositoryId.from_hex(repository)
def fault(event):
    if event == "restore-action-renamed":
        os.kill(os.getpid(), signal.SIGKILL)
with (
    ReboundRestoreStore.open(Path(path), repository) as store,
    ReboundRestoreReader.open(Path(path), repository) as reader,
):
    store._metadata.fault = fault
    _restore(store, reader, WorkspaceId.from_hex(space), b"restore", StagedPlanId.from_hex(plan))
"""


def probe(scratch: Path) -> None:
    with TemporaryDirectory(dir=scratch, prefix="medium-restore-") as fixture:
        base = Path(fixture)
        parent, stage, store_path = (base / name for name in ("live", "stage", "store"))
        for directory in (parent, stage):
            directory.mkdir(mode=0o700)
        space, repository = "38" * 16, "76" * 32
        cli = [
            sys.executable,
            "-B",
            "-m",
            "yeokcham",
            "--profile",
            "managed-rebind-restore",
            "--store",
            str(store_path),
            "--repository",
            repository,
        ]

        def run(*args: str) -> dict:
            result = subprocess.run(
                [*cli, *args], capture_output=True, check=False, timeout=300
            )
            assert result.returncode == 0, (args, result.stdout, result.stderr)
            return json.loads(result.stdout)

        run("init")
        run(
            "attach",
            space,
            "--parent",
            str(parent),
            "--staging",
            str(stage),
            "--leaf",
            "work",
            "--key",
            "attach",
            "--token",
            space,
        )
        work = parent / "work"
        length, remainder = divmod(100 * 1024 * 1024, 10_000)

        def body(index: int) -> bytes:
            return bytes([index % 251]) * (length + (index < remainder))

        for index in range(10_000):
            (work / f"f{index:05}").write_bytes(body(index))

        saved = run("save", space, "--key", "target")
        file = work / "f00000"
        later = b"p" * len(body(0))
        file.write_bytes(b"s" * len(body(0)))
        assert run("save", space, "--key", "baseline")["save"] > saved["save"]
        file.write_bytes(later)
        started = time.monotonic()
        plan = run(
            "restore-plan", space, "--save", str(saved["save"]), "--key", "restore"
        )
        plan_time = time.monotonic() - started
        assert plan["actions"] == [{"path": "f00000", "kind": "exchange"}], plan
        started = time.monotonic()
        killed = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                WORKER,
                str(store_path),
                repository,
                space,
                plan["confirm"],
            ],
            capture_output=True,
            check=False,
            timeout=300,
        )
        interrupted_time = time.monotonic() - started
        assert killed.returncode == -signal.SIGKILL, (killed.stdout, killed.stderr)
        assert file.read_bytes() == body(0)

        restore = ("restore", space, "--key", "restore", "--confirm", plan["confirm"])
        started = time.monotonic()
        done = run(*restore)
        resume_time = time.monotonic() - started
        assert done["status"] == "Done", done
        assert run(*restore) == done
        history = run("history", space)
        assert history["cursor"] == saved["save"]
        assert len(tuple(work.glob("f*"))) == 10_000
        for index in range(10_000):
            assert (work / f"f{index:05}").read_bytes() == body(index)

        from yeokcham.identities import RepositoryId

        with ReboundRestoreStore.open(
            store_path, RepositoryId.from_hex(repository)
        ) as store:
            with store._metadata._connection(read_only=False) as db:
                (retained,) = db.execute(
                    "SELECT retained FROM restore_materialized WHERE operation=?",
                    (bytes.fromhex(done["operation"]),),
                ).fetchone()
            tree = content.Verifier(store._metadata._files.read).snapshot(
                SnapshotId(retained)
            )
            assert list(tree) == [(b"0",)] and tree[(b"0",)].data == later
        print(
            json.dumps(
                {
                    "files": 10_000,
                    "bytes": 100 * 1024 * 1024,
                    "plan_seconds": plan_time,
                    "before_kill_seconds": interrupted_time,
                    "resume_seconds": resume_time,
                    "result": done,
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    probe(Path(sys.argv[1]).resolve(strict=True))
