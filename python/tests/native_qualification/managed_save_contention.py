"""Measure a small edited Space queued behind two large same-Store Saves."""

import argparse
import json
import os
import shlex
import signal
import statistics
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from foreground_inspection import fixture, run, with_source
from managed_save_latency import FILES, expected, row, wait_for


def build_load(base, cpus, stack):
    program = base / "build.c"
    with program.open("w") as source:
        print("extern unsigned mix(unsigned);", file=source)
        for function in range(64):
            print(f"unsigned build{function}(unsigned a) {{", file=source)
            for step in range(128):
                print(f"a = mix(a ^ {function * 128 + step}u);", file=source)
            print("return a; }", file=source)
    workers = []
    for cpu in cpus:
        compile_one = shlex.join(["cc", "-O2", "-c", str(program), "-o", "/dev/null"])
        build = subprocess.Popen(
            [
                "taskset",
                "-c",
                str(cpu),
                "sh",
                "-ec",
                f"while :; do {compile_one}; done",
            ],
            start_new_session=True,
        )
        stack.callback(stop, build, group=True)
        workers.append(build)
    return workers


def stop(child, *, group=False):
    if child.poll() is None:
        if group:
            os.killpg(child.pid, signal.SIGTERM)
        else:
            child.terminate()
        try:
            child.wait(timeout=60)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait(timeout=15)


def measure(base, source, repetitions, build_cpus, expect_overlap, setup_timeout):
    projects, runtime = (base / name for name in ("projects", "runtime"))
    for directory in (projects, runtime):
        directory.mkdir(mode=0o700)
    work = projects / "small"
    work.mkdir()
    environment = with_source(
        dict(
            os.environ,
            XDG_STATE_HOME=str(base / "state"),
            YEOKCHAM_QUALIFICATION_STARTS="1",
        ),
        source,
    )
    small_rows = fixture(work, 1)
    initial, _, _ = run(work, environment, "init")
    assert initial["state"] == expected(small_rows)
    small_space = initial["space"]
    projects_by_space = {small_space: work}
    states = {small_space: initial["state"]}
    for index in range(2):
        name = f"large-{index}"
        attached, _, _ = run(
            projects, environment, "attach", name, "--from", initial["reference"]
        )
        other = projects / name
        large_rows = fixture(other, FILES)
        states[attached["space"]] = expected(large_rows)
        projects_by_space[attached["space"]] = other
    large_spaces = set(projects_by_space) - {small_space}
    service = Path(__file__).with_name("managed_save_phases.py").resolve()
    arguments = [
        sys.executable,
        "-B",
        str(service),
        "service-run",
        "--runtime-dir",
        str(runtime),
        "--interval",
        "3600",
    ]
    with ExitStack() as stack:
        child = stack.enter_context(
            subprocess.Popen(
                arguments,
                cwd=work,
                env=environment,
                stdout=subprocess.PIPE,
                bufsize=0,
                start_new_session=True,
            )
        )
        stack.callback(stop, child)
        checked = set()

        def ready(event):
            if event["status"] == "Checked":
                assert event["last_state"] == states[event["space"]], event
                checked.add(event["space"])
            return event["status"] == "Ready"

        assert wait_for(child, ready, timeout=setup_timeout)["spaces"] == 3
        assert checked == set(projects_by_space)
        builds = build_load(base, build_cpus, stack)
        time.sleep(0.5)
        small_samples = []
        for sequence in range(1, repetitions + 1):
            large_states, starts = {}, {}
            for index, space in enumerate(sorted(large_spaces)):
                body = f"large edit {sequence} {index}\n".encode()
                large_states[space] = expected((row(b"f00000", body), *large_rows[1:]))
            for index, space in enumerate(sorted(large_spaces)):
                (projects_by_space[space] / "f00000").write_bytes(
                    f"large edit {sequence} {index}\n".encode()
                )
            while starts.keys() != large_spaces:
                event = wait_for(
                    child, lambda event: event["status"] == "WorkerStarted"
                )
                assert event["space"] in large_spaces, event
                starts[event["space"]] = event["started_ns"]
            body = f"small edit {sequence}\n".encode()
            (work / "f00000").write_bytes(body)
            write_end = time.monotonic_ns()
            expected_states = large_states | {
                small_space: expected((row(b"f00000", body),)),
            }
            pending, reports = set(projects_by_space), {}
            while pending:
                event = wait_for(child, lambda event: event["status"] == "Checked")
                space = event["space"]
                pending.remove(space)
                assert event["last_save"] == sequence + (space in large_spaces)
                assert event["last_state"] == expected_states[space], event
                reports[space] = event["timing"] | {"state": event["last_state"]}
            small = reports[small_space]
            first_large_done = min(
                reports[space]["worker_end_ns"] for space in large_spaces
            )
            if expect_overlap:
                assert small["worker_end_ns"] < first_large_done, reports
            assert all(worker.poll() is None for worker in builds)
            small_samples.append((small["report_ns"] - write_end) / 1e9)
            print(
                json.dumps(
                    {
                        "sequence": sequence,
                        "small_write_end_ns": write_end,
                        "small_space": small_space,
                        "small_receipt_seconds": small_samples[-1],
                        "small_submitted_after_hint_seconds": (
                            small["submitted_ns"] - small["hint_ns"]
                        )
                        / 1e9,
                        "small_worker_before_first_large_done_seconds": (
                            first_large_done - small["worker_start_ns"]
                        )
                        / 1e9,
                        "all_jobs": reports,
                    }
                ),
                flush=True,
            )
        print(
            json.dumps(
                {
                    "small_median_seconds": statistics.median(small_samples),
                    "small_raw_seconds": small_samples,
                }
            ),
            flush=True,
        )
    for space, project in projects_by_space.items():
        result, _, _ = run(project, environment, "history-verify")
        assert result["verified"][-1]["state"] == expected_states[space], result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "scratch", type=Path, help="existing Btrfs directory below /home"
    )
    parser.add_argument(
        "--source", type=Path, required=True, help="python/src under test"
    )
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--setup-timeout", type=int, default=600, metavar="SECONDS")
    parser.add_argument("--build-cpus", type=int, nargs="*", default=[])
    parser.add_argument(
        "--expect-overlap",
        action="store_true",
        help="require the small job to finish before both large jobs",
    )
    arguments = parser.parse_args()
    if arguments.repetitions < 1:
        parser.error("--repetitions must be positive")
    if arguments.setup_timeout < 1:
        parser.error("--setup-timeout must be positive")
    print(
        json.dumps(
            {
                "source": str(arguments.source),
                "cpu_affinity": sorted(os.sched_getaffinity(0)),
                "build_cpus": arguments.build_cpus,
                "initial_load": os.getloadavg(),
            }
        ),
        flush=True,
    )
    with TemporaryDirectory(
        prefix="save-contention-", dir=arguments.scratch
    ) as scratch:
        measure(
            Path(scratch),
            arguments.source.resolve(),
            arguments.repetitions,
            arguments.build_cpus,
            arguments.expect_overlap,
            arguments.setup_timeout,
        )


if __name__ == "__main__":
    main()
