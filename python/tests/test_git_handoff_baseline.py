"""Reproduce the local interruption and exact handoff workload with Git worktrees."""

import io
import os
import select
import signal
import subprocess
import sys
import tarfile
from pathlib import Path


def _git(path, *args):
    return subprocess.check_output(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        env=os.environ
        | {
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
            "GIT_TERMINAL_PROMPT": "0",
            "LC_ALL": "C",
        },
        stderr=subprocess.PIPE,
        timeout=20,
    )


def _record(path, role):
    (path / "answer").write_bytes(f"{role}: complete\n".encode())
    (path / "run").write_bytes(b"#!/bin/sh\ncat answer\n")
    (path / "run").chmod(0o755)
    os.symlink("answer", path / "current")
    _git(path, "add", "answer", "run", "current")
    _git(path, "commit", "-qm", "exact handoff")
    return _git(path, "rev-parse", "HEAD").strip()


def test_git_exact_handoff_baseline_after_process_death(tmp_path):
    repo = tmp_path / "root"
    repo.mkdir()
    _git(repo, "init", "--quiet", "-b", "trunk")
    (repo / "answer").write_bytes(b"start\n")
    _git(repo, "add", "answer")
    _git(repo, "commit", "-qm", "seed")
    worktrees = {role: tmp_path / role for role in "ABC"}
    for role, path in worktrees.items():
        _git(repo, "worktree", "add", "-q", "-b", role, str(path))
    with subprocess.Popen(
        [sys.executable, __file__, str(worktrees["B"])], stdout=subprocess.PIPE
    ) as participant:
        try:
            assert participant.stdout is not None
            assert select.select([participant.stdout], [], [], 20)[0]
            original = participant.stdout.readline().strip()
            assert original == _git(repo, "rev-parse", "B").strip()
        finally:
            if participant.poll() is None:
                participant.kill()
        assert participant.wait(timeout=10) == -signal.SIGKILL

    other = {role: _record(worktrees[role], role) for role in "AC"}
    later = worktrees["B"]
    assert (later / "answer").read_bytes() == b"B: unpublished continuation\n"
    assert (later / "scratch").read_bytes() == b"unfinished work\n"
    _git(later, "add", "answer", "scratch")
    _git(later, "commit", "-qm", "retain later work")
    assert _git(repo, "rev-parse", "B").strip() != original
    archive = _git(repo, "archive", "--format=tar", original.decode("ascii"))
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as output:
        assert sorted(output.getnames()) == ["answer", "current", "run"]
        member = output.extractfile("answer")
        assert member is not None and member.read() == b"B: complete\n"
        assert output.getmember("current").linkname == "answer"
        assert output.getmember("run").mode & 0o111
    for role, exact in other.items():
        assert _git(repo, "rev-parse", role).strip() == exact


if __name__ == "__main__":
    work = Path(sys.argv[1])
    handoff = _record(work, "B")
    (work / "answer").write_bytes(b"B: unpublished continuation\n")
    (work / "scratch").write_bytes(b"unfinished work\n")
    print(handoff.decode("ascii"), flush=True)
    signal.pause()
