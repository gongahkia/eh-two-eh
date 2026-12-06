"""Exercise the local supervisor with subprocesses and actual Linux wake hints."""

import json
import os
import signal
import socket
import subprocess
import sys
import time
from concurrent.futures import Future
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
import test_restore_executor_qualification as executor
from yeokcham import managed_service
from yeokcham.attachment_control import AttachmentToken
from yeokcham.identities import WorkspaceId
from yeokcham.managed_capture import (
    ManagedCaptureReader,
    ManagedCaptureStore,
    ManagedStatus,
)
from yeokcham.managed_service import _Schedule

REPO, SPACE = executor.REPO, executor.SPACE


def test_isolated_hint_is_quicker_than_a_burst_and_burst_is_bounded():
    schedule = _Schedule(60)
    schedule.hint(10)
    assert schedule.due == 10.25
    schedule.hint(10.125)
    assert schedule.due == 10.625
    schedule.hint(14.875)
    assert schedule.due == 15


def test_due_small_edit_can_run_while_two_large_checks_are_busy(monkeypatch, tmp_path):
    repository = managed_service.ManagedRepository(tmp_path, REPO)
    spaces = tuple(WorkspaceId(bytes([n]) * 16) for n in range(3))
    jobs = tuple(managed_service._Job(repository, space) for space in spaces)
    small, *large = jobs
    stopping = Event()
    active = {}
    visited = set()
    events = []
    now = 1.0
    wide_hints = False
    small_hint = None

    class WorkerPool:
        def submit(self, function, job):
            assert function is managed_service._work
            result = Future()
            if job not in visited:
                visited.add(job)
                result.set_result(
                    managed_service._Result(
                        ManagedStatus(job.space, False, None, 1, None, None),
                        None,
                        job == small,
                    )
                )
            else:
                assert job not in active
                active[job] = result
                if job == small:
                    assert set(active) == set(jobs)
                    assert small_hint is not None and now >= small_hint + 0.25
                    assert all(not active[wide].done() for wide in large)
                    stopping.set()
            return result

        def shutdown(self, *, cancel_futures):
            assert cancel_futures

    class Hints:
        def drain(self):
            nonlocal small_hint, wide_hints
            if events and events[-1].get("status") == "Ready" and not wide_hints:
                wide_hints = True
                return False, large
            if set(large) <= active.keys() and small_hint is None:
                small_hint = now
                return False, (small,)
            return False, ()

        def wait(self, delay):
            advance(delay)

    def advance(*args, **kwargs):
        nonlocal now
        now += 0.1
        assert now < 4, "small edit remained queued behind the large checks"

    monkeypatch.setattr(managed_service, "_pool", WorkerPool)
    monkeypatch.setattr(managed_service, "_spaces", lambda _: spaces)
    monkeypatch.setattr(managed_service, "notify_ready", lambda: None)
    monkeypatch.setattr(managed_service, "wait", advance)
    monkeypatch.setattr(
        managed_service,
        "time",
        SimpleNamespace(
            CLOCK_BOOTTIME=time.CLOCK_BOOTTIME,
            clock_gettime=lambda _: now,
            monotonic=lambda: now,
        ),
    )
    assert managed_service._supervise(
        (repository,), stopping, events.append, 60, False, Hints()
    )


def command(path, *args):
    return [
        sys.executable,
        "-B",
        "-m",
        "yeokcham",
        "--profile",
        "managed",
        "--store",
        str(path),
        "--repository",
        REPO.hex(),
        *args,
    ]


@pytest.fixture
def registered(tmp_path):
    with executor.attached(tmp_path, store_type=ManagedCaptureStore) as fixture:
        store, path, work, _ = fixture
        store.register_managed(SPACE)
        runtime = tmp_path / "runtime"
        runtime.mkdir(mode=0o700)
        yield path, work, runtime


def wait_for(check, *, until=15):
    deadline = time.monotonic() + until
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.05)
    pytest.fail("timed out waiting for managed service")


def contents(path):
    with ManagedCaptureReader.open(path, REPO) as reader:
        state = reader.inspect_managed(SPACE)
        if (
            state is not None
            and state.failure is None
            and state.last_capture is not None
        ):
            entry = reader.read_snapshot(
                state.last_capture.identity, max_file_bytes=100
            ).get((b"nested", b"file"))
            if entry is not None:
                return entry.data
    return None


def test_service_readiness_nested_edits_worker_restart_and_process_restart(registered):
    path, work, runtime = registered
    nested = work / "nested"
    nested.mkdir()
    member = nested / "file"
    member.write_bytes(b"startup")
    addr = str(runtime / "n")
    run = command(path, "service-run", "--runtime-dir", str(runtime))
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
        notify.bind(addr)
        notify.settimeout(20)
        with subprocess.Popen(
            run,
            start_new_session=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=os.environ | {"NOTIFY_SOCKET": addr},
        ) as service:
            try:
                assert b"READY=1" in notify.recv(4096)
                assert contents(path) == b"startup"
                member.write_bytes(b"nested edit")
                wait_for(lambda: contents(path) == b"nested edit")
                competing = subprocess.run(
                    [*run, "--once"], capture_output=True, check=False, timeout=5
                )
                assert (
                    competing.returncode == 1 and b"already running" in competing.stderr
                )

                def worker():
                    children = Path(f"/proc/{service.pid}/task/{service.pid}/children")
                    for child in children.read_text().split():
                        try:
                            if (
                                b"spawn_main"
                                in (Path("/proc") / child / "cmdline").read_bytes()
                            ):
                                return int(child)
                        except FileNotFoundError:
                            pass
                    return None

                os.kill(wait_for(worker), signal.SIGKILL)
                member.write_bytes(b"after worker death")
                wait_for(lambda: contents(path) == b"after worker death")
            finally:
                os.killpg(service.pid, signal.SIGINT)
                out, error = service.communicate(timeout=15)
            assert service.returncode == 0, (out, error)
            assert b"capture worker exited" in out
            assert not error
    member.write_bytes(b"edit while service stopped")
    reopened = subprocess.run(
        [*run, "--once"], capture_output=True, check=False, timeout=20
    )
    assert reopened.returncode == 0, reopened.stderr
    assert contents(path) == b"edit while service stopped"


def test_cli_pause_persists_and_unstable_first_pass_never_claims_ready(registered):
    path, work, runtime = registered
    os.mkfifo(work / "unsupported")
    run = command(path, "service-run", "--runtime-dir", str(runtime), "--once")
    blocked = subprocess.run(run, capture_output=True, check=False, timeout=20)
    assert blocked.returncode == 1
    status = json.loads(blocked.stdout)
    assert status["status"] == "Blocked" and status["last_save"] is None
    changed = subprocess.run(
        command(path, "managed-pause", SPACE.hex()),
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert changed.returncode == 0 and json.loads(changed.stdout)["status"] == "Paused"
    (work / "unsupported").unlink()
    (work / "unrecorded").write_bytes(b"pending work")
    result = subprocess.run(run, capture_output=True, check=False, timeout=20)
    assert result.returncode == 0 and json.loads(result.stdout)["status"] == "Paused"
    with ManagedCaptureReader.open(path, REPO) as reader:
        assert reader.history(SPACE) == ()


def test_one_blocked_space_does_not_starve_two_independent_spaces(registered):
    path, work, runtime = registered
    os.mkfifo(work / "unsupported")
    with ManagedCaptureStore.open(path, REPO) as store:
        for number in (1, 2):
            space = WorkspaceId(bytes([number]) * 16)
            store.register_workspace(space)
            store.attach(
                space,
                parent=work.parent,
                staging=path.parent / "provision",
                leaf=f"two-{number}".encode(),
                key=f"attach-{number}".encode(),
                token=AttachmentToken(bytes([number]) * 16),
            )
            store.register_managed(space)
            (work.parent / f"two-{number}" / "independent").write_bytes(bytes([number]))
    run = command(path, "service-run", "--runtime-dir", str(runtime), "--once")
    result = subprocess.run(run, capture_output=True, check=False, timeout=20)
    assert result.returncode == 1
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert sorted(row["status"] for row in rows) == ["Blocked", "Checked", "Checked"]
    with ManagedCaptureReader.open(path, REPO) as reader:
        assert reader.history(SPACE) == ()
        for number in (1, 2):
            space = WorkspaceId(bytes([number]) * 16)
            (saved,) = reader.history(space)
            assert reader.read_snapshot(saved.identity, max_file_bytes=1)[
                (b"independent",)
            ].data == bytes([number])


def test_periodic_full_scan_recovers_changes_when_native_hints_are_unavailable(
    registered,
):
    path, work, runtime = registered
    nested = work / "nested"
    nested.mkdir()
    member = nested / "file"
    member.write_bytes(b"startup")
    wrapper = """
import errno
import sys
from yeokcham import managed_service
from yeokcham.cli import main
def unavailable():
    raise OSError(errno.ENOSPC, "fixture watch capacity")
managed_service.DirectoryHints = unavailable
raise SystemExit(main(sys.argv[1:]))
"""
    args = command(
        path, "service-run", "--runtime-dir", str(runtime), "--interval", "1"
    )
    with subprocess.Popen(
        [sys.executable, "-B", "-c", wrapper, *args[4:]],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as service:
        try:
            wait_for(lambda: contents(path) == b"startup")
            member.write_bytes(b"periodic edit without hints")
            wait_for(lambda: contents(path) == b"periodic edit without hints")
        finally:
            service.terminate()
            out, error = service.communicate(timeout=15)
        assert service.returncode == 0, (out, error)


def test_wake_clock_jump_reconciles_without_native_hints(registered):
    path, work, runtime = registered
    nested = work / "nested"
    nested.mkdir()
    member = nested / "file"
    member.write_bytes(b"before wake")
    wake = path.parent / "wake-clock"
    # reproduce the clock discontinuity without suspending the host
    wrapper = """
import errno
import sys
import time
from pathlib import Path
from yeokcham import managed_service
from yeokcham.cli import main
def unavailable():
    raise OSError(errno.ENOSPC, "fixture watch capacity")
wake = Path(sys.argv[1])
original = time.clock_gettime
def clock_gettime(clock):
    observed = original(clock)
    return observed + 120 if clock == time.CLOCK_BOOTTIME and wake.exists() else observed
managed_service.DirectoryHints = unavailable
time.clock_gettime = clock_gettime
raise SystemExit(main(sys.argv[2:]))
"""
    args = command(
        path, "service-run", "--runtime-dir", str(runtime), "--interval", "3600"
    )
    with subprocess.Popen(
        [sys.executable, "-B", "-c", wrapper, str(wake), *args[4:]],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as service:
        try:
            wait_for(lambda: contents(path) == b"before wake")
            member.write_bytes(b"missed until wake")
            assert contents(path) == b"before wake"
            wake.touch()
            wait_for(lambda: contents(path) == b"missed until wake")
        finally:
            service.terminate()
            out, error = service.communicate(timeout=15)
        assert service.returncode == 0, (out, error)
        assert {"status": "Reconciling", "reason": "wake"} in [
            json.loads(line) for line in out.splitlines()
        ]


def test_native_queue_overflow_reconciles_missed_nested_edit(registered, tmp_path):
    path, work, runtime = registered
    nested = work / "nested"
    nested.mkdir()
    member = nested / "file"
    member.write_bytes(b"startup")
    cap = int(Path("/proc/sys/fs/inotify/max_queued_events").read_text())
    assert 0 < cap <= 65536, "fixture requires a bounded native event queue"
    receipt = tmp_path / "overflow.jsonl"
    addr = str(runtime / "n")
    run = command(path, "service-run", "--runtime-dir", str(runtime))

    with (
        socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify,
        receipt.open("wb") as stdout,
    ):
        notify.bind(addr)
        notify.settimeout(20)
        with subprocess.Popen(
            run,
            stdout=stdout,
            stderr=subprocess.PIPE,
            env=os.environ | {"NOTIFY_SOCKET": addr},
        ) as service:
            try:
                assert b"READY=1" in notify.recv(4096)
                assert contents(path) == b"startup"
                os.kill(service.pid, signal.SIGSTOP)
                status = Path(f"/proc/{service.pid}/status")
                wait_for(lambda: "\nState:\tT" in status.read_text())
                try:
                    noise = work / "temporary"
                    # Alternating create and delete events cannot coalesce.
                    for _ in range(cap // 2 + 8):
                        fd = os.open(noise, os.O_CREAT | os.O_EXCL | os.O_RDONLY, 0o600)
                        os.close(fd)
                        noise.unlink()
                    member.write_bytes(b"edit after queue filled")
                finally:
                    os.kill(service.pid, signal.SIGCONT)
                wait_for(lambda: b'"reason": "watch-overflow"' in receipt.read_bytes())
                wait_for(lambda: contents(path) == b"edit after queue filled")
            finally:
                service.terminate()
                _, error = service.communicate(timeout=15)
            assert service.returncode == 0, error
    with ManagedCaptureReader.open(path, REPO) as reader:
        assert len(reader.history(SPACE)) == 2
