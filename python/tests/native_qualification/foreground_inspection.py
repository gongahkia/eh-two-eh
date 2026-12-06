"""Measure contextual inspection and private attachment on qualified local Btrfs."""

import argparse
import hashlib
import json
import os
import resource
import shutil
import sqlite3
import stat
import statistics
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from managed_save_latency import BYTES, FILES, expected, row

EDIT = b"Dock 7\n"


def fixture(work, files):
    size, remainder = divmod(BYTES, FILES)
    rows = []
    for index in range(files):
        name = f"f{index:05}"
        data = (
            b"Dock 2\n"
            if index == 0
            else hashlib.shake_256(index.to_bytes(4, "big")).digest(
                size + (index < remainder)
            )
        )
        (work / name).write_bytes(data)
        rows.append(row(name.encode(), data))
    return rows


def run(work, environment, *arguments, profile=None, timeout=600):
    command = [sys.executable, "-B"]
    if profile is not None:
        command += ["-m", "cProfile", "-o", str(profile)]
    command += ["-m", "yeokcham", *arguments, "--json"]
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.monotonic_ns()
    completed = subprocess.run(
        command,
        cwd=work,
        env=environment,
        capture_output=True,
        check=False,
        timeout=timeout,
    )
    elapsed = time.monotonic_ns() - started
    assert completed.returncode == 0, (command, completed.stdout, completed.stderr)
    done = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = done.ru_utime + done.ru_stime - usage.ru_utime - usage.ru_stime
    return json.loads(completed.stdout)["result"], elapsed / 1e9, cpu


def with_source(environment, source):
    checkout = Path(__file__).resolve().parents[2] / "src"
    known_paths = os.environ.get("PYTHONPATH", "").split(os.pathsep)
    paths = [str(source), *(p for p in known_paths if p and Path(p) != checkout)]
    return environment | {"PYTHONPATH": os.pathsep.join(paths)}


def check_attached(work, attached):
    assert sorted(item.name for item in work.iterdir()) == sorted(
        item.name for item in attached.iterdir()
    )
    for original in work.glob("f*"):
        found = attached / original.name
        assert stat.S_ISREG(found.stat().st_mode)
        assert bool(found.stat().st_mode & 0o111) == bool(
            original.stat().st_mode & 0o111
        )
        assert found.read_bytes() == original.read_bytes(), found


def measure(base, files, sources, repetitions, profiles, setup_timeout, operations):
    projects = base / "projects"
    projects.mkdir(mode=0o700)
    work = projects / "work"
    work.mkdir()
    environment = dict(
        os.environ,
        XDG_STATE_HOME=str(base / "state"),
        PYTHONPYCACHEPREFIX=str(base / "pycache"),
    )
    versions = {name: with_source(environment, source) for name, source in sources}
    for name, source in sources:
        subprocess.run(
            [sys.executable, "-m", "compileall", "-q", str(source / "yeokcham")],
            env=versions[name],
            check=True,
            timeout=60,
        )
    rows = fixture(work, files)
    original = expected(rows)
    modified = expected((row(b"f00000", EDIT), *rows[1:]))
    initial, _, _ = run(work, versions["baseline"], "init", timeout=setup_timeout)
    assert initial["state"] == original
    trials = {
        "recorded": (("status", "--recorded"), False),
        "status": (("status",), False),
        "diff-clean": (("diff",), False),
        "diff-edit": (("diff",), True),
        "attach": (("attach", "checkout", "--from", initial["reference"]), False),
        "history": (("history", "--limit", "50"), False),
    }
    samples = {}
    for operation in operations:
        command, changed = trials[operation]
        target = work / "f00000"
        target.write_bytes(EDIT if changed else b"Dock 2\n")
        for repetition in range(repetitions + (profiles is not None)):
            profiling = repetition == repetitions
            order = sources if repetition % 2 == 0 else sources[::-1]
            for name, _ in order:
                profile = profiles / f"{operation}-{name}.prof" if profiling else None
                attached = projects / f"checkout-{name}-{repetition}"
                invocation = (
                    ("attach", attached.name, *command[2:])
                    if operation == "attach"
                    else command
                )
                result, seconds, cpu = run(
                    projects if operation == "attach" else work,
                    versions[name],
                    *invocation,
                    profile=profile,
                )
                if operation in ("status", "recorded"):
                    assert result["cursor"] == {"save": 0, "state": original}
                    assert result["working_check"] == (
                        "recorded" if operation == "recorded" else "live"
                    )
                    assert result["working_state"] == (
                        "unknown" if operation == "recorded" else "clean"
                    )
                elif operation == "history":
                    assert result["saves"] == [
                        {"save": 0, "parent": None, "state": original}
                    ]
                elif operation.startswith("diff"):
                    assert result["from"]["state"] == original
                    assert result["to"]["state"] == (modified if changed else original)
                    assert [change["path"] for change in result["changes"]] == (
                        ["f00000"] if changed else []
                    )
                    if changed:
                        assert result["changes"][0]["patch"][-2:] == [
                            "-Dock 2\n",
                            "+Dock 7\n",
                        ]
                else:
                    assert result["state"] == original
                    check_attached(work, attached)
                    shutil.rmtree(attached)
                sample = {
                    "operation": operation,
                    "version": name,
                    "seconds": seconds,
                    "cpu_seconds": cpu,
                    "profiled": profiling,
                }
                if not profiling:
                    samples.setdefault((operation, name), []).append(seconds)
                print(json.dumps(sample), flush=True)
    for (operation, name), values in samples.items():
        print(
            json.dumps(
                {
                    "operation": operation,
                    "version": name,
                    "median_seconds": statistics.median(values),
                    "raw_seconds": values,
                }
            ),
            flush=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "scratch", type=Path, help="existing Btrfs directory below /home"
    )
    parser.add_argument(
        "--baseline", type=Path, required=True, help="baseline python/src"
    )
    parser.add_argument("--candidate", type=Path, help="candidate python/src")
    parser.add_argument(
        "--files", type=int, default=FILES, choices=range(1, FILES + 1), metavar="N"
    )
    parser.add_argument("--repetitions", type=int, default=4)
    default_operations = ("recorded", "status", "diff-clean", "diff-edit", "attach")
    parser.add_argument(
        "--operation",
        action="append",
        choices=(*default_operations, "history"),
        help="measure only this command, repeat to select multiple commands",
    )
    parser.add_argument("--setup-timeout", type=int, default=600, metavar="SECONDS")
    parser.add_argument(
        "--profiles", type=Path, help="existing directory for cProfile files"
    )
    arguments = parser.parse_args()
    if arguments.repetitions < 1:
        parser.error("--repetitions must be positive")
    if arguments.setup_timeout < 1:
        parser.error("--setup-timeout must be positive")
    if arguments.profiles is not None:
        arguments.profiles = arguments.profiles.resolve()
    mount = subprocess.check_output(
        ["findmnt", "-n", "-o", "FSTYPE,OPTIONS", "-T", arguments.scratch], text=True
    ).strip()
    filesystem, options = mount.split(maxsplit=1)
    if filesystem != "btrfs" or "noatime" not in options.split(","):
        parser.error("a local Btrfs mount with noatime is required")
    print(
        json.dumps(
            {
                "python": sys.version.split()[0],
                "sqlite": sqlite3.sqlite_version,
                "mount": mount,
                "files": arguments.files,
                "cpu_affinity": sorted(os.sched_getaffinity(0)),
                "initial_load": os.getloadavg(),
            }
        ),
        flush=True,
    )
    sources = [("baseline", arguments.baseline.resolve())]
    if arguments.candidate is not None:
        sources.append(("candidate", arguments.candidate.resolve()))
    with TemporaryDirectory(prefix="inspection-", dir=arguments.scratch) as temporary:
        measure(
            Path(temporary),
            arguments.files,
            sources,
            arguments.repetitions,
            arguments.profiles,
            arguments.setup_timeout,
            arguments.operation or default_operations,
        )


if __name__ == "__main__":
    main()
