"""Bounded foreground supervisor for registered managed Spaces."""

import multiprocessing
import os
import signal
import socket
import stat
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from .errors import ContentError
from .identities import RepositoryId, WorkspaceId
from .managed_capture import ManagedCaptureStore, ManagedStatus
from .managed_rebind import managed_store_types
from .managed_watch import DirectoryHints, WatchTree
from .object_files import StoreError, check_runtime, private_stat
from .observation import ObservationEvidence, _fd

_REGULAR_WORKERS = 2
_QUICK_CHECK_ENTRIES = 128
_QUICK_CHECK_BYTES = 1024 * 1024


@dataclass(frozen=True)
class ManagedRepository:
    path: Path
    identity: RepositoryId
    profile: str = "managed"


@dataclass(frozen=True)
class _Job:
    repository: ManagedRepository
    space: WorkspaceId


@dataclass
class _Schedule:
    due: float
    dirty_since: float | None = None
    quick_check: bool = False

    def hint(self, now: float) -> None:
        quiet = 0.5
        if self.dirty_since is None:
            self.dirty_since = now
            # React promptly to an isolated edit and give a burst more time.
            quiet = 0.25
        self.due = min(now + quiet, self.dirty_since + 5)


@dataclass(frozen=True)
class _Result:
    status: ManagedStatus
    watches: WatchTree | None
    quick_check: bool


def status_fields(status: ManagedStatus) -> dict[str, object]:
    last = status.last_capture
    return {
        "space": status.space.hex(),
        "status": "Paused"
        if status.paused
        else (
            "Blocked"
            if status.failure
            else "Waiting"
            if status.checked_ns is None
            else "Checked"
        ),
        "last_save": None if last is None else last.identity.sequence,
        "last_state": None if last is None else last.snapshot.hex(),
        "checked_ns": status.checked_ns,
        "failure": status.failure,
        "pending_key": None if status.pending_key is None else status.pending_key.hex(),
    }


@dataclass(frozen=True)
class _WorkerRefused:
    failure: str


_worker_stores: OrderedDict[ManagedRepository, ManagedCaptureStore] = OrderedDict()


def _worker_store(repository: ManagedRepository) -> ManagedCaptureStore:
    writer = _worker_stores.get(repository)
    if writer is not None:
        writer._metadata._files.check_binding()
        writer._metadata._marker()
        check_runtime(repository.path)
        _worker_stores.move_to_end(repository)
        return writer
    writer_type, _ = managed_store_types(repository.profile)
    writer = writer_type.open(repository.path, repository.identity)
    _worker_stores[repository] = writer
    if len(_worker_stores) > 4:
        _, evicted = _worker_stores.popitem(last=False)
        evicted.close()
    return writer


def _work(job: _Job) -> _Result | _WorkerRefused:
    watched: WatchTree | None = None
    quick_check = False

    def evidence(observed: ObservationEvidence) -> None:
        nonlocal watched, quick_check
        quick_check = (
            len(observed.entries) <= _QUICK_CHECK_ENTRIES
            and sum(
                entry.stamp.size
                for entry in observed.entries
                if not stat.S_ISDIR(entry.stamp.mode)
            )
            <= _QUICK_CHECK_BYTES
        )
        watched = (
            observed.root_path,
            (
                ((), observed.root.identity),
                *(
                    (entry.path, entry.stamp.identity)
                    for entry in observed.entries
                    if stat.S_ISDIR(entry.stamp.mode)
                ),
            ),
        )

    try:
        writer = _worker_store(job.repository)
        status = writer.reconcile_managed(job.space, on_observed=evidence)
    except (StoreError, ContentError, OSError) as error:
        evicted = _worker_stores.pop(job.repository, None)
        if evicted is not None:
            evicted.close()
        return _WorkerRefused(str(error))
    return _Result(status, watched, quick_check)


def _spaces(repository: ManagedRepository) -> tuple[WorkspaceId, ...]:
    writer_type, reader_type = managed_store_types(repository.profile)
    try:
        with reader_type.open(repository.path, repository.identity) as reader:
            return reader.managed_spaces()
    except StoreError as error:
        if error.code != "RecoveryRequired":
            raise
        # SQLite can leave a cold journal after rollback. Read through the
        # admitted writer's checked connection while the sidecar exists.
        with writer_type.open(repository.path, repository.identity) as writer:
            return writer.managed_spaces()


@contextmanager
def _lease(path: Path) -> Iterator[None]:
    import fcntl

    flags = os.O_NOFOLLOW | os.O_CLOEXEC
    with _fd(os.open(path, os.O_DIRECTORY | os.O_RDONLY | flags)) as directory:
        private_stat(directory, directory=True)
        with _fd(
            os.open(
                "yeokcham-v2-service.lock",
                os.O_RDWR | os.O_CREAT | os.O_NONBLOCK | flags,
                0o600,
                dir_fd=directory,
            )
        ) as fd:
            private_stat(fd, directory=False)
            if os.fstat(fd).st_nlink != 1:
                raise StoreError("InvalidStore", "managed service lock is hard linked")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise StoreError(
                    "Busy", "managed service is already running"
                ) from error
            yield


def notify_ready() -> None:
    address = os.environ.get("NOTIFY_SOCKET")
    if address:
        if address.startswith("@"):
            address = "\0" + address[1:]
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(
                b"READY=1\nSTATUS=Initial managed reconciliation complete", address
            )


def _worker_signals() -> None:
    # Let the supervisor finish any in-flight Save before closing the pool.
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def check_worker_runtime() -> None:
    if not os.access("/dev/shm", os.W_OK | os.X_OK):
        raise StoreError(
            "UnsupportedRuntime",
            "Automatic Saves need writable shared memory at /dev/shm.",
        )


def _pool() -> ProcessPoolExecutor:
    check_worker_runtime()
    return ProcessPoolExecutor(
        max_workers=_REGULAR_WORKERS + 1,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=_worker_signals,
    )


def supervise(
    repositories: tuple[ManagedRepository, ...],
    runtime: Path,
    stopping: Event,
    report: Callable[[dict[str, object]], None],
    *,
    interval: float = 60,
    once: bool = False,
) -> bool:
    """Run a bounded worker pool and reconcile all registered Spaces on schedule."""
    if not repositories or len(set(repositories)) != len(repositories):
        raise ValueError("managed service requires distinct repositories")
    if not 1 <= interval <= 86400:
        raise ValueError("managed reconciliation interval requires 1..86400 seconds")
    with _lease(runtime):
        try:
            hints: DirectoryHints[_Job] | None = DirectoryHints()
        except OSError:
            hints = None
        try:
            return _supervise(repositories, stopping, report, interval, once, hints)
        finally:
            if hints is not None:
                hints.close()


def _supervise(
    repositories: tuple[ManagedRepository, ...],
    stopping: Event,
    report: Callable[[dict[str, object]], None],
    interval: float,
    once: bool,
    hints: DirectoryHints[_Job] | None,
) -> bool:
    schedule: dict[_Job, _Schedule] = {}
    running: dict[Future[_Result | _WorkerRefused], _Job] = {}
    visited: dict[_Job, bool] = {}
    next_refresh = 0.0
    ready = False
    refresh_ok = False
    suspended = time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()
    pool = _pool()

    def resume_workers(job: _Job, now: float) -> ProcessPoolExecutor:
        report(
            {
                "store": str(job.repository.path),
                "space": job.space.hex(),
                "status": "Retrying",
                "failure": "capture worker exited",
            }
        )
        for lost in (job, *running.values()):
            schedule[lost].due = now + 1
            visited.pop(lost, None)
        pool.shutdown(cancel_futures=True)
        running.clear()
        return _pool()

    try:
        while not stopping.is_set():
            now = time.monotonic()
            offset = time.clock_gettime(time.CLOCK_BOOTTIME) - now
            if offset - suspended > 1:
                report({"status": "Reconciling", "reason": "wake"})
                for timing in schedule.values():
                    timing.due = now
                next_refresh = now
            suspended = offset

            if now >= next_refresh:
                refresh_ok = True
                for repository in repositories:
                    try:
                        for space in _spaces(repository):
                            schedule.setdefault(_Job(repository, space), _Schedule(now))
                    except (StoreError, ContentError, OSError) as error:
                        refresh_ok = False
                        report(
                            {
                                "store": str(repository.path),
                                "status": "Blocked",
                                "failure": str(error),
                            }
                        )
                next_refresh = now + interval

            for future in tuple(running):
                if not future.done():
                    continue
                job = running.pop(future)
                try:
                    result = future.result()
                except BrokenProcessPool:
                    pool = resume_workers(job, now)
                    break
                if isinstance(result, _WorkerRefused):
                    visited[job] = False
                    schedule[job].quick_check = False
                    report(
                        {
                            "store": str(job.repository.path),
                            "space": job.space.hex(),
                            "status": "Blocked",
                            "failure": result.failure,
                        }
                    )
                else:
                    visited[job] = result.status.failure is None or result.status.paused
                    schedule[job].quick_check = (
                        result.quick_check and result.status.failure is None
                    )
                    if hints is not None and result.watches is not None:
                        hints.replace(job, result.watches)
                    report(
                        {
                            "store": str(job.repository.path),
                            **status_fields(result.status),
                        }
                    )

            if once and all(job in visited for job in schedule):
                return (
                    refresh_ok
                    and bool(schedule)
                    and all(visited[job] for job in schedule)
                )
            if (
                not ready
                and refresh_ok
                and schedule
                and all(visited.get(job, False) for job in schedule)
            ):
                notify_ready()
                report({"status": "Ready", "spaces": len(schedule)})
                ready = True

            if hints is not None:
                overflow, dirty = hints.drain()
                if overflow:
                    report({"status": "Reconciling", "reason": "watch-overflow"})
                for job in schedule.keys() if overflow else dirty:
                    if job in schedule:
                        schedule[job].hint(now)
            active = set(running.values())
            candidates = sorted(
                (
                    job
                    for job in schedule
                    if job not in active and (not once or job not in visited)
                ),
                key=lambda job: schedule[job].due,
            )
            available = max(0, _REGULAR_WORKERS - len(running))
            selected = candidates[:available]
            # A hint for a Space last observed to be small can use one extra
            # worker while both regular workers are occupied. The previous
            # footprint only affects scheduling, and every check scans in full.
            if (
                not once
                and len(running) == _REGULAR_WORKERS
                and not any(schedule[job].quick_check for job in active)
            ):
                for job in candidates:
                    timing = schedule[job]
                    if timing.due > now:
                        break
                    if timing.quick_check and timing.dirty_since is not None:
                        selected.append(job)
                        break
            for job in selected:
                timing = schedule[job]
                if timing.due > now:
                    break
                try:
                    running[pool.submit(_work, job)] = job
                except BrokenProcessPool:
                    pool = resume_workers(job, now)
                    break
                timing.due, timing.dirty_since = now + interval, None

            deadline = (
                min(next_refresh, *(schedule[job].due for job in candidates))
                if candidates
                else next_refresh
            )
            delay = max(0.02, min(1, deadline - now))
            if running:
                wait(running, timeout=0.1, return_when=FIRST_COMPLETED)
            elif hints is not None:
                hints.wait(delay)
            else:
                stopping.wait(delay)
        return ready
    finally:
        pool.shutdown(cancel_futures=True)
