"""Measure the fixed warm automatic Save fixture on qualified local Btrfs."""

import argparse
import hashlib
import json
import math
import os
import select
import sqlite3
import statistics
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from yeokcham import codec, content
from yeokcham.identities import TreeId

FILES = 10_000
BYTES = 100 * 1024 * 1024
TRIALS = 12
TARGET = 5.0


def row(name, body):
    identity = content.write_content((body,), lambda *_: None, expected_size=len(body))
    return content.File(name, content.Mode.REGULAR, identity)


def expected(rows):
    tree = TreeId(codec.object_id(content.encode_tree(rows)).raw)
    return codec.object_id(content.encode_snapshot(tree)).hex()


def wait_for(child, predicate, *, timeout=180):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        ready, _, _ = select.select(
            [child.stdout], [], [], max(0, until - time.monotonic())
        )
        assert ready, "automatic Save receipt timed out"
        raw = child.stdout.readline()
        assert raw, f"service exited with {child.poll()}"
        event = json.loads(raw)
        assert event["status"] != "Blocked", event
        if predicate(event):
            return event
    raise RuntimeError("the expected service event is missing")


def measure(base, setup_timeout, spaces, phases=False):
    projects, runtime = (base / name for name in ("projects", "runtime"))
    for directory in (projects, runtime):
        directory.mkdir(mode=0o700)
    work = projects / "work"
    work.mkdir()
    command = [sys.executable, "-B", "-m", "yeokcham"]
    environment = dict(os.environ, XDG_STATE_HOME=str(base / "state"))
    size, remainder = divmod(BYTES, FILES)
    rows = []
    for index in range(FILES):
        name = f"f{index:05}".encode("ascii")
        body = hashlib.shake_256(index.to_bytes(4, "big")).digest(
            size + (index < remainder)
        )
        (work / name.decode("ascii")).write_bytes(body)
        rows.append(row(name, body))
    edits = []
    for index in range(1, TRIALS + 1):
        body = hashlib.shake_256(b"edit" + index.to_bytes(4, "big")).digest(size + 1)
        edits.append((body, expected((row(b"f00000", body), *rows[1:]))))
    initialized = subprocess.run(
        [*command, "init", "--json"],
        cwd=work,
        env=environment,
        capture_output=True,
        check=True,
        timeout=setup_timeout,
    )
    initial_state = expected(rows)
    initial = json.loads(initialized.stdout)
    assert initial["result"]["state"] == initial_state
    projects_by_space = {initial["space"]: work}
    if spaces == 2:
        other = projects / "other"
        attached = subprocess.run(
            [
                *command,
                "attach",
                str(other),
                "--from",
                initial["result"]["reference"],
                "--json",
            ],
            cwd=projects,
            env=environment,
            capture_output=True,
            check=True,
            timeout=setup_timeout,
        )
        second = json.loads(attached.stdout)
        projects_by_space[second["result"]["space"]] = other
        assert len(projects_by_space) == spaces
    service = (
        [
            sys.executable,
            "-B",
            str(Path(__file__).resolve().with_name("managed_save_phases.py")),
        ]
        if phases
        else command
    )
    with subprocess.Popen(
        [*service, "service-run", "--runtime-dir", str(runtime)],
        cwd=work,
        env=environment,
        stdout=subprocess.PIPE,
        bufsize=0,
    ) as child:
        try:

            def initialized_all(event):
                if event["status"] == "Checked":
                    assert event["space"] in projects_by_space
                    assert event["last_state"] == initial_state
                return event["status"] == "Ready"

            assert wait_for(child, initialized_all)["spaces"] == spaces
            samples = []
            for sequence, (body, state) in enumerate(edits, 1):
                starts = {}
                for space, project in projects_by_space.items():
                    (project / "f00000").write_bytes(body)
                    starts[space] = time.monotonic_ns()
                while starts:
                    checked = wait_for(
                        child,
                        lambda event, sequence=sequence, starts=starts: (
                            event.get("last_save") == sequence
                            and event["space"] in starts
                        ),
                    )
                    space = checked["space"]
                    received = time.monotonic_ns()
                    started = starts.pop(space)
                    elapsed = (received - started) / 1_000_000_000
                    assert checked["last_state"] == state
                    samples.append(elapsed)
                    sample = {"save": sequence, "seconds": elapsed, "state": state}
                    if spaces > 1:
                        sample["space"] = space
                    if phases:
                        sample["timing"] = checked["timing"] | {
                            "write_end_ns": started,
                            "receipt_ns": received,
                        }
                    print(json.dumps(sample), flush=True)
            return samples
        finally:
            child.terminate()
            try:
                child.wait(timeout=15)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=15)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "scratch", type=Path, help="existing Btrfs directory below /home"
    )
    parser.add_argument(
        "--setup-timeout",
        type=int,
        default=180,
        metavar="SECONDS",
        help="deadline for cold initialization before timing any edits (default: 180)",
    )
    parser.add_argument("--spaces", type=int, choices=(1, 2), default=1)
    parser.add_argument(
        "--phases",
        action="store_true",
        help="include per-Save supervisor and worker phase timings in nanoseconds",
    )
    arguments = parser.parse_args()
    if arguments.setup_timeout <= 0:
        parser.error("--setup-timeout must be a positive number of seconds")
    mount = subprocess.check_output(
        ["findmnt", "-n", "-o", "FSTYPE,OPTIONS", "-T", arguments.scratch], text=True
    ).strip()
    filesystem, options = mount.split(maxsplit=1)
    if filesystem != "btrfs" or "noatime" not in options.split(","):
        parser.error("a local Btrfs mount with noatime is required")
    profile = {
        "python": sys.version.split()[0],
        "sqlite": sqlite3.sqlite_version,
        "mount": mount,
        "files": FILES,
        "bytes": BYTES,
        "trials": TRIALS,
        "spaces": arguments.spaces,
        "setup_timeout_seconds": arguments.setup_timeout,
    }
    if arguments.phases:
        profile["cpu_affinity"] = sorted(os.sched_getaffinity(0))
        profile["initial_load"] = os.getloadavg()
        profile["phase_measurements"] = True
    print(json.dumps(profile), flush=True)
    with TemporaryDirectory(prefix="managed-save-", dir=arguments.scratch) as scratch:
        samples = measure(
            Path(scratch), arguments.setup_timeout, arguments.spaces, arguments.phases
        )
    p95 = sorted(samples)[math.ceil(0.95 * len(samples)) - 1]
    print(
        json.dumps(
            {
                "median_seconds": statistics.median(samples),
                "p95_seconds": p95,
                "target_seconds": TARGET,
                "passed": p95 <= TARGET,
            }
        )
    )
    return int(p95 > TARGET)


if __name__ == "__main__":
    raise SystemExit(main())
