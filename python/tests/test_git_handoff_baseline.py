"""Run the same local interruption and exact handoff with Git and Jujutsu."""

import io
import os
import select
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest
from agent_composition_fixture import WORKLOADS
from test_contextual_cli import result

_ENV = os.environ | {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_TERMINAL_PROMPT": "0",
    "JJ_CONFIG": "/dev/null",
    "LC_ALL": "C",
}


def _process(path, *args):
    return subprocess.run(
        args, cwd=path, env=_ENV, capture_output=True, check=False, timeout=20
    )


def _run(path, *args):
    result = _process(path, *args)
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


@pytest.mark.skipif(shutil.which("git") is None, reason="Git binary unavailable")
def test_pinned_git_checkout_round_trip_preserves_original_work(tmp_path):
    source, checkouts = tmp_path / "source", tmp_path / "checkouts"
    source.mkdir()
    checkouts.mkdir(mode=0o700)
    _git(source, "init", "-q")
    (source / "settings.txt").write_text("gate=A\n")
    (source / ".gitattributes").write_text("settings.txt export-ignore\n")
    _git(source, "add", ".")
    _git(source, "commit", "-qm", "Baseline")
    pin = _git(source, "rev-parse", "HEAD").strip().decode()
    (source / "settings.txt").write_text("staged value\n")
    _git(source, "add", "settings.txt")
    (source / "settings.txt").write_text("unstaged value\n")
    (source / "draft").write_text("private to source\n")
    index = (source / ".git" / "index").read_bytes()

    return_path, trial = checkouts / "return", checkouts / "trial"
    _git(checkouts, "clone", "--no-local", "--no-checkout", "--", source, return_path)
    _git(return_path, "switch", "--detach", pin)
    trial.mkdir()
    env = _ENV | {"GIT_INDEX_FILE": str(tmp_path / "index")}
    for arguments in (
        ("read-tree", pin),
        ("checkout-index", "--all", f"--prefix={trial}/"),
    ):
        subprocess.run(["git", *arguments], cwd=return_path, env=env, check=True)

    state = tmp_path / "state"
    assert (trial / "settings.txt").read_text() == "gate=A\n"
    assert not (trial / ".git").exists() and not (trial / "draft").exists()
    result(trial, state, "init")
    (trial / "settings.txt").write_text("gate=B\n")
    (trial / "trial-draft").write_text("private to trial\n")
    saved = result(trial, state, "save")["reference"]
    result(checkouts, state, "attach", "reviewed", "--from", saved)
    diff = _process(
        checkouts,
        "git",
        "diff",
        "--no-index",
        "--binary",
        "--no-ext-diff",
        "--no-textconv",
        "--",
        "return/settings.txt",
        "reviewed/settings.txt",
    )
    assert diff.returncode == 1, diff.stderr
    patch = tmp_path / "selected.patch"
    patch.write_bytes(diff.stdout)
    _git(return_path, "apply", "-p2", "--check", "--index", patch)
    _git(return_path, "apply", "-p2", "--index", patch)
    assert _git(return_path, "diff", "--cached", "--name-only") == b"settings.txt\n"
    assert (return_path / "settings.txt").read_text() == "gate=B\n"
    assert not (return_path / "trial-draft").exists()
    assert (source / "settings.txt").read_text() == "unstaged value\n"
    assert (source / "draft").read_text() == "private to source\n"
    assert (source / ".git" / "index").read_bytes() == index
    assert _git(source, "rev-parse", "HEAD").strip().decode() == pin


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


@pytest.mark.parametrize("tool", ("git", "jj"))
@pytest.mark.parametrize("workload", WORKLOADS)
def test_three_exact_revisions_conflict_and_compose(tmp_path, tool, workload):
    if tool == "jj" and shutil.which("jj") is None:
        pytest.skip("Jujutsu binary unavailable")
    root = tmp_path / tool
    root.mkdir()
    if tool == "git":
        _git(root, "init", "-q", "-b", "accepted")
    else:
        _jj(root, "git", "init", "--no-colocate")
    (root / "shared").write_bytes(workload.base)
    if tool == "git":
        _git(root, "add", "shared")
        _git(root, "commit", "-qm", "agreed base")
        base = _git(root, "rev-parse", "accepted").strip().decode()
    else:
        _jj(root, "describe", "-m", "agreed base")
        base = _jj_revision(root, "@").decode()
        _jj(root, "bookmark", "create", "accepted", "-r", base)

    revisions = []
    agents = []
    for role, edit in zip(
        "ABC", (workload.left, workload.right, workload.conflicting), strict=True
    ):
        work = tmp_path / role
        if tool == "git":
            _git(root, "worktree", "add", "-qb", role, str(work), base)
        else:
            _jj(root, "workspace", "add", "--name", role, "-r", base, str(work))
        (work / "shared").write_bytes(edit)
        (work / "private").write_bytes(role.encode() + b" private")
        if tool == "git":
            _git(work, "commit", "-qm", "selected revision", "shared")
            exact = _git(work, "rev-parse", "HEAD").strip().decode()
        else:
            _jj(work, "commit", "-m", "selected revision", "shared")
            exact = _jj_revision(work, "@-").decode()
        revisions.append(exact)
        agents.append((role, work))
    a, b, c = revisions
    if tool == "git":
        started = time.monotonic()
        conflict = _process(
            root, "git", "merge-tree", "--write-tree", "--name-only", a, c
        )
        assert conflict.returncode == 1 and b"shared" in conflict.stdout.splitlines()
        assert _git(root, "rev-parse", "accepted").strip().decode() == base
        merged_tree = _git(root, "merge-tree", "--write-tree", a, b).strip().decode()
        assert _git(root, "show", f"{merged_tree}:shared") == workload.merged
        preview_seconds = time.monotonic() - started
        combined = (
            _git(
                root,
                "commit-tree",
                merged_tree,
                "-p",
                a,
                "-p",
                b,
                "-m",
                "selected pair",
            )
            .strip()
            .decode()
        )
        _git(root, "update-ref", "refs/heads/accepted", combined, base)
        assert _git(root, "ls-tree", "--name-only", "accepted").splitlines() == [
            b"shared"
        ]
        assert (root / "shared").read_bytes() == workload.base
    else:
        reviewer = tmp_path / "reviewer"
        _jj(root, "workspace", "add", "--name", "reviewer", "-r", base, str(reviewer))
        started = time.monotonic()
        _jj(reviewer, "new", "-m", "inspect conflicting pair", a, c)
        conflicts = _jj(reviewer, "resolve", "--list").splitlines()
        assert len(conflicts) == 1 and conflicts[0].startswith(b"shared ")
        assert _jj_revision(root, "accepted").decode() == base
        _jj(reviewer, "new", "-m", "selected pair", a, b)
        assert _jj(reviewer, "file", "show", "shared") == workload.merged
        preview_seconds = time.monotonic() - started
        _jj(reviewer, "bookmark", "set", "accepted", "-r", "@")
        assert _jj(root, "file", "list", "-r", "accepted").splitlines() == [b"shared"]
        assert (root / "shared").read_bytes() == workload.base

    for role, work in agents:
        assert (work / "private").read_bytes() == role.encode() + b" private"
    print(f"{tool} previews including CLI and validation: {preview_seconds:.3f}s")
