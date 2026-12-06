"""Bench-only timing around the normal managed worker and supervisor.

Spans include nested calls, so publication includes writes, syncs and retained
verification. All timestamps share the host monotonic clock.
"""

import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from functools import wraps

from yeokcham import cli, managed_service
from yeokcham.detached_store import DetachedStore
from yeokcham.object_files import ObjectFiles
from yeokcham.observation import _Detached, _Scan

clock = time.monotonic_ns
cpu_clock = time.process_time_ns
_hints = {}
_results = {}
_spans = {}
_counts = {}
_installed = False


def _record(name, started, cpu_started):
    wall = clock() - started
    cpu = cpu_clock() - cpu_started
    span = _spans.setdefault(name, [0, 0, 0])
    span[0] += wall
    span[1] += cpu
    span[2] += 1


def _time_method(owner, method, phase):
    original = getattr(owner, method)

    @wraps(original)
    def timed(*args, **kwargs):
        started, cpu_started = clock(), cpu_clock()
        try:
            return original(*args, **kwargs)
        finally:
            _record(phase, started, cpu_started)

    setattr(owner, method, timed)


def _install_worker_timers():
    global _installed
    if _installed:
        return
    _installed = True
    for owner, method, phase in (
        (managed_service, "_worker_store", "store_admission"),
        (_Scan, "recheck", "second_scan"),
        (DetachedStore, "_publish", "publication"),
        (DetachedStore, "_verify", "retained_verification"),
        (ObjectFiles, "sync_present_frame", "present_object_sync"),
        (ObjectFiles, "sync_existing", "resolved_object_sync"),
        (ObjectFiles, "put", "new_object_writes"),
        (ObjectFiles, "sync_existing_directory", "object_directory_sync"),
    ):
        _time_method(owner, method, phase)

    original_snapshot = _Scan.snapshot
    original_put = _Detached.put

    def snapshot(scan, root):
        started, cpu_started = clock(), cpu_clock()
        try:
            return original_snapshot(scan, root)
        finally:
            _record("first_scan", started, cpu_started)
            _counts["spool_bytes"] += scan.detached.end

    def put(detached, identity, raw):
        _counts["encoded_frames"] += 1
        original_put(detached, identity, raw)

    _Scan.snapshot = snapshot
    _Detached.put = put

    original_transaction = DetachedStore._transaction

    @contextmanager
    def transaction(store, name):
        started, cpu_started = clock(), cpu_clock()
        try:
            with original_transaction(store, name) as connection:
                yield connection
        finally:
            _record(f"transaction.{name}", started, cpu_started)

    DetachedStore._transaction = transaction

    original_locked = ObjectFiles.locked

    @contextmanager
    def locked(files, name, **options):
        started, cpu_started = clock(), cpu_clock()
        with original_locked(files, name, **options):
            if name in ("metadata-access", "publication"):
                _record(f"lock_admission.{name}", started, cpu_started)
            yield

    ObjectFiles.locked = locked


def _timed_work(job, submitted, hint):
    _install_worker_timers()
    _spans.clear()
    _counts.update(spool_bytes=0, encoded_frames=0)
    started, cpu_started = clock(), cpu_clock()
    if os.environ.get("YEOKCHAM_QUALIFICATION_STARTS"):
        event = {
            "status": "WorkerStarted",
            "space": job.space.hex(),
            "started_ns": started,
            "submitted_ns": submitted,
        }
        os.write(sys.stdout.fileno(), (json.dumps(event) + "\n").encode())
    result = managed_service._work(job)
    finished = clock()
    return result, {
        "hint_ns": hint,
        "submitted_ns": submitted,
        "worker_start_ns": started,
        "worker_end_ns": finished,
        "worker_cpu_ns": cpu_clock() - cpu_started,
        "observation": dict(_counts),
        "spans": {
            name: {"wall_ns": wall, "cpu_ns": cpu, "calls": count}
            for name, (wall, cpu, count) in _spans.items()
        },
    }


class _TimedHints(managed_service.DirectoryHints):
    def drain(self):
        overflow, dirty = super().drain()
        if dirty:
            now = clock()
            for job in dirty:
                _hints.setdefault(job, now)
        return overflow, dirty


class _TimedExecutor(ProcessPoolExecutor):
    def submit(self, function, job):
        assert function is managed_service._work
        future = super().submit(_timed_work, job, clock(), _hints.pop(job, None))
        original_result = future.result

        def finish():
            result, timing = original_result()
            _results[(str(job.repository.path), job.space.hex())] = timing
            return result

        # The stock scheduler still consumes the actual worker result.
        future.result = finish
        return future


def main():
    owner = cli if hasattr(cli, "supervise") else managed_service
    original_supervise = owner.supervise

    def supervise(repositories, runtime, stopping, report, **options):
        def timed_report(event):
            timing = _results.pop((event.get("store"), event.get("space")), None)
            if timing is not None:
                event = event | {"timing": timing | {"report_ns": clock()}}
            report(event)

        return original_supervise(
            repositories, runtime, stopping, timed_report, **options
        )

    owner.supervise = supervise
    managed_service.DirectoryHints = _TimedHints
    managed_service.ProcessPoolExecutor = _TimedExecutor
    return cli.main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
