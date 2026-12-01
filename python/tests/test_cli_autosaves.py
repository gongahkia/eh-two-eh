import shutil
import subprocess
from pathlib import Path

import pytest
from yeokcham import cli_autosaves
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

    def systemctl(*args):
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
    for _ in range(2):
        assert cli_autosaves.manage(store, repo, "enable")["status"] == "active"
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
        lambda *args: (
            "LoadState=loaded\nUnitFileState=enabled\nFragmentPath=/different/file\nActiveState=active\nSubState=running\n"
        ),
    )
    with pytest.raises(StoreError, match="already provided"):
        cli_autosaves.manage(store, repo, "disable")
