"""Run the same local interruption and exact handoff with Git and Jujutsu."""

import io
import os
import select
import shutil
import signal
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

_ENV = os.environ | {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_TERMINAL_PROMPT": "0",
    "JJ_CONFIG": "/dev/null",
    "LC_ALL": "C",
}


def _run(path, *args):
    result = subprocess.run(
        args, cwd=path, env=_ENV, capture_output=True, check=False, timeout=20
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _git(path, *args):
    return _run(
        path,
        "git",
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=/dev/null",
        *args,
    )


def _jj(path, *args):
    return _run(
        path,
        "jj",
        "--no-pager",
        "--color=never",
        "--config",
        'user.name="Fixture"',
        "--config",
        'user.email="fixture@example.invalid"',
        *args,
    )


def _files(path, role):
    (path / "answer").write_bytes(f"{role}: complete\n".encode())
    (path / "run").write_bytes(b"#!/bin/sh\ncat answer\n")
    (path / "run").chmod(0o755)
    os.symlink("answer", path / "current")


def _record_git(path, role):
    _files(path, role)
    _git(path, "add", "answer", "run", "current")
    _git(path, "commit", "-qm", "exact handoff")
    return _git(path, "rev-parse", "HEAD").strip()


def _record_jj(path, role):
    _files(path, role)
    _jj(path, "describe", "-m", "exact handoff")
    _jj(path, "bookmark", "create", f"done-{role}", "-r", "@")
    exact = _jj_revision(path, "@")
    _jj(path, "new")
    return exact


def _jj_revision(path, selector):
    return _jj(
        path,
        "--ignore-working-copy",
        "log",
        "--no-graph",
        "-r",
        selector,
        "-T",
        "commit_id",
    ).strip()


def _kill_after_ack(path, tool, role):
    with subprocess.Popen(
        [sys.executable, __file__, str(path), tool, role], stdout=subprocess.PIPE
    ) as participant:
        try:
            assert participant.stdout is not None
            assert select.select([participant.stdout], [], [], 20)[0]
            exact = participant.stdout.readline().strip()
            assert exact
        finally:
            if participant.poll() is None:
                participant.kill()
        assert participant.wait(timeout=10) == -signal.SIGKILL
    assert (
        path / "answer"
    ).read_bytes() == f"{role}: unpublished continuation\n".encode()
    assert (path / "scratch").read_bytes() == b"unfinished work\n"
    return exact


@pytest.mark.parametrize("cut", "ABC")
def test_git_exact_handoff_baseline_after_process_death(tmp_path, cut):
    repo = tmp_path / "root"
    repo.mkdir()
    _git(repo, "init", "--quiet", "-b", "trunk")
    (repo / "answer").write_bytes(b"start\n")
    _git(repo, "add", "answer")
    _git(repo, "commit", "-qm", "seed")
    worktrees = {role: tmp_path / role for role in "ABC"}
    for role, path in worktrees.items():
        _git(repo, "worktree", "add", "-q", "-b", role, str(path))
    original = _kill_after_ack(worktrees[cut], "git", cut)
    assert original == _git(repo, "rev-parse", cut).strip()
    other = {role: _record_git(worktrees[role], role) for role in "ABC" if role != cut}
    later = worktrees[cut]
    _git(later, "add", "answer", "scratch")
    _git(later, "commit", "-qm", "retain later work")
    assert _git(repo, "rev-parse", cut).strip() != original
    archive = _git(repo, "archive", "--format=tar", original.decode("ascii"))
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as output:
        assert sorted(output.getnames()) == ["answer", "current", "run"]
        member = output.extractfile("answer")
        assert member is not None and member.read() == f"{cut}: complete\n".encode()
        assert output.getmember("current").linkname == "answer"
        assert output.getmember("run").mode & 0o111
    for role, exact in other.items():
        assert _git(repo, "rev-parse", role).strip() == exact


@pytest.mark.skipif(shutil.which("jj") is None, reason="Jujutsu binary unavailable")
@pytest.mark.parametrize("cut", "ABC")
def test_jujutsu_exact_handoff_baseline_after_process_death(tmp_path, cut):
    repo = tmp_path / "root"
    repo.mkdir()
    _jj(repo, "git", "init", "--no-colocate")
    (repo / "answer").write_bytes(b"start\n")
    _jj(repo, "describe", "-m", "seed")
    revision = _jj_revision(repo, "@").decode("ascii")
    worktrees = {role: tmp_path / role for role in "ABC"}
    for role, path in worktrees.items():
        _jj(repo, "workspace", "add", "--name", role, "-r", revision, str(path))

    original = _kill_after_ack(worktrees[cut], "jj", cut)
    assert original == _jj_revision(repo, f"done-{cut}")
    other = {role: _record_jj(worktrees[role], role) for role in "ABC" if role != cut}
    later = worktrees[cut]
    _jj(later, "describe", "-m", "retain later work")
    assert _jj_revision(later, "@") != original
    handoff = tmp_path / "handoff"
    _jj(repo, "workspace", "add", "-r", original.decode("ascii"), str(handoff))
    assert sorted(path.name for path in handoff.iterdir() if path.name != ".jj") == [
        "answer",
        "current",
        "run",
    ]
    assert (handoff / "answer").read_bytes() == f"{cut}: complete\n".encode()
    assert (handoff / "current").readlink() == Path("answer")
    assert (handoff / "run").stat().st_mode & 0o111
    assert (later / "scratch").read_bytes() == b"unfinished work\n"
    for role, exact in other.items():
        assert _jj_revision(repo, f"done-{role}") == exact


if __name__ == "__main__":
    work = Path(sys.argv[1])
    record = {"git": _record_git, "jj": _record_jj}[sys.argv[2]]
    role = sys.argv[3]
    handoff = record(work, role)
    (work / "answer").write_bytes(f"{role}: unpublished continuation\n".encode())
    (work / "scratch").write_bytes(b"unfinished work\n")
    print(handoff.decode("ascii"), flush=True)
    signal.pause()


@pytest.mark.parametrize("tool", ("git", "jj"))
def test_local_exact_selection_reaches_peer_before_explicit_acceptance(tmp_path, tool):
    if tool == "jj" and shutil.which("jj") is None:
        pytest.skip("Jujutsu binary unavailable")
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "--quiet", "-b", "main")
    (seed / "base").write_bytes(b"public base")
    _git(seed, "add", "base")
    _git(seed, "commit", "-qm", "agreed base")
    base = _git(seed, "rev-parse", "HEAD").decode().strip()
    relay = tmp_path / "offline-relay"
    _git(tmp_path, "clone", "--quiet", "--bare", str(seed), str(relay))
    sender, recipient = tmp_path / "sender", tmp_path / "recipient"
    for working in (sender, recipient):
        if tool == "git":
            _git(tmp_path, "clone", "--quiet", str(relay), str(working))
        else:
            _jj(tmp_path, "git", "clone", "--no-colocate", str(relay), str(working))
    (sender / "shared").write_bytes(b"chosen Save bytes")
    (sender / "private").write_bytes(b"private bytes")
    if tool == "git":
        _git(sender, "switch", "-qc", "candidate")
        _git(sender, "add", "shared")
        _git(sender, "commit", "-qm", "selected file")
        exact = _git(sender, "rev-parse", "HEAD").decode().strip()
        _git(sender, "push", "origin", "refs/heads/candidate")
        _git(
            recipient,
            "fetch",
            "origin",
            "refs/heads/candidate:refs/remotes/origin/candidate",
        )
        assert _git(recipient, "rev-parse", "main").decode().strip() == base
        assert (
            _git(recipient, "rev-parse", "origin/candidate").decode().strip() == exact
        )
        assert _git(recipient, "show", f"{exact}:shared") == b"chosen Save bytes"
        assert _git(recipient, "ls-tree", "--name-only", exact).splitlines() == [
            b"base",
            b"shared",
        ]
        assert not (recipient / "shared").exists()
        _git(recipient, "update-ref", "refs/heads/main", exact, base)
        assert _git(recipient, "rev-parse", "main").decode().strip() == exact
    else:
        _jj(recipient, "bookmark", "create", "accepted", "-r", base)
        _jj(sender, "commit", "-m", "selected file", "shared")
        exact = _jj_revision(sender, "@-").decode()
        _jj(sender, "bookmark", "create", "candidate", "-r", exact)
        _jj(sender, "git", "push", "--remote", "origin", "-b", "candidate")
        _jj(recipient, "git", "fetch", "--remote", "origin", "-b", "candidate")
        assert _jj_revision(recipient, "accepted").decode() == base
        assert _jj_revision(recipient, "candidate@origin").decode() == exact
        assert (
            _jj(recipient, "file", "show", "-r", exact, "shared")
            == b"chosen Save bytes"
        )
        assert _jj(recipient, "file", "list", "-r", exact).splitlines() == [
            b"base",
            b"shared",
        ]
        assert not (recipient / "shared").exists()
        _jj(recipient, "bookmark", "set", "accepted", "-r", exact)
        assert _jj_revision(recipient, "accepted").decode() == exact
    assert (sender / "private").read_bytes() == b"private bytes"
    assert not (recipient / "private").exists()
