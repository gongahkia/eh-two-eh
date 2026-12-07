import shutil
import subprocess
from pathlib import Path

import pytest
from yeokcham import cli_autosaves
from yeokcham.errors import Code, ContentError
from yeokcham.identities import RepositoryId
from yeokcham.object_files import StoreError


def test_repository_service_lifecycle(tmp_path, monkeypatch):
    repo = RepositoryId(b"r" * 32)
    store = tmp_path / 'a space % "$' / "store"
    store.parent.mkdir(mode=0o700)
    store.mkdir(mode=0o700)
    path, config = cli_autosaves.unit(store, repo)
    assert "%%" in config and "\\x22" in config
    active = False
    calls = []

    def systemctl(*args, timeout=None):
        nonlocal active
        calls.append(args)
        if args[0] == "enable":
            assert Path(args[-1]).read_text() == config
            active = True
        if args[0] == "disable":
            active = False
        return (
            "LoadState=loaded\nActiveState=active\nSubState=running\n"
            f"FragmentPath={path}\nUnitFileState=enabled\n"
            if active
            else "LoadState=not-found\nActiveState=inactive\nSubState=dead\nFragmentPath=\nUnitFileState=\n"
        )

    monkeypatch.setattr(cli_autosaves, "_control", systemctl)
    assert not cli_autosaves.manage(store, repo, "status")["enabled"]
    assert not path.exists()
    assert cli_autosaves.manage(store, repo, "enable")["status"] == "active"
    installed = path.stat()
    assert cli_autosaves.manage(store, repo, "enable")["status"] == "active"
    assert path.stat().st_ino == installed.st_ino
    assert ("stop", path.name) not in calls
    if shutil.which("systemd-analyze"):
        subprocess.run(
            ["systemd-analyze", "--user", "--man=no", "verify", path], check=True
        )
    for _ in range(2):
        assert not cli_autosaves.manage(store, repo, "disable")["enabled"]
    assert calls.count(("disable", "--now", path.name)) == 1
    monkeypatch.setattr(
        cli_autosaves,
        "_control",
        lambda *args, **kwargs: (
            "LoadState=loaded\nUnitFileState=enabled\nFragmentPath=/different/file\nActiveState=active\nSubState=running\n"
        ),
    )
    with pytest.raises(StoreError, match="already provided"):
        cli_autosaves.manage(store, repo, "disable")


@pytest.mark.parametrize("failure", ["stop", "daemon-reload"])
def test_switching_executables_stops_old_definition_and_retries(
    tmp_path, monkeypatch, failure
):
    repo = RepositoryId(b"r" * 32)
    store = tmp_path / "store"
    store.mkdir(mode=0o700)
    path, old_definition = cli_autosaves.unit(store, repo)
    path.parent.mkdir(mode=0o700)
    path.write_text(old_definition)
    path.chmod(0o600)
    monkeypatch.setattr(cli_autosaves.sys, "executable", "/new/venv/bin/python")
    _, new_definition = cli_autosaves.unit(store, repo)
    running = True
    failure_pending = True
    calls = []

    def systemctl(*args, timeout=None):
        nonlocal running, failure_pending
        command = args[0]
        calls.append(command)
        if command == "stop":
            assert running and path.read_text() == old_definition
        if command == failure and failure_pending:
            failure_pending = False
            raise ContentError(Code.UNAVAILABLE, "fixture interruption")
        if command == "stop":
            running = False
        if command in ("daemon-reload", "enable"):
            assert not running and path.read_text() == new_definition
        if command == "enable":
            running = True
        return (
            "LoadState=loaded\nUnitFileState=enabled\n"
            f"FragmentPath={path}\n"
            f"ActiveState={'active' if running else 'inactive'}\nSubState=fixture\n"
        )

    monkeypatch.setattr(cli_autosaves, "_control", systemctl)
    with pytest.raises(ContentError, match="fixture interruption"):
        cli_autosaves.manage(store, repo, "enable")
    assert running == (failure == "stop")
    expected_definition = old_definition if running else new_definition
    assert path.read_text() == expected_definition
    assert list(path.parent.iterdir()) == [path]
    assert cli_autosaves.manage(store, repo, "enable")["status"] == "active"
    assert path.read_text() == new_definition
    assert calls.count("stop") == (2 if failure == "stop" else 1)


def test_workspace_status_only_reports_an_identified_login_service(
    tmp_path, monkeypatch
):
    repo = RepositoryId(b"r" * 32)
    store = tmp_path / "store"
    path, config = cli_autosaves.unit(store, repo)
    assert cli_autosaves.installed_service_state(store, repo) is None
    path.parent.mkdir()
    path.write_text(config)

    def show(state, fragment):
        def systemctl(*args, timeout):
            assert args[0] == "show" and timeout == 0.5
            return (
                f"LoadState=loaded\nUnitFileState=enabled\nFragmentPath={fragment}\n"
                f"ActiveState={state}\nSubState=exited\n"
            )

        return systemctl

    for state in ("active", "inactive"):
        monkeypatch.setattr(cli_autosaves, "_control", show(state, path))
        assert cli_autosaves.installed_service_state(store, repo) == state
    monkeypatch.setattr(cli_autosaves, "_control", show("active", tmp_path / "foreign"))
    assert cli_autosaves.installed_service_state(store, repo) is None

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(cli_autosaves, "_control", timeout)
    assert cli_autosaves.installed_service_state(store, repo) is None
