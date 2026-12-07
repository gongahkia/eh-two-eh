"""Manage a login-scoped systemd user service for one admitted repository."""

import fcntl
import hashlib
import os
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from .cli_context import PROFILE, _private_directory
from .errors import Code, ContentError
from .identities import RepositoryId
from .object_files import StoreError, private_stat
from .observation import _fd


def _argument(value: str) -> str:
    # ExecStart uses systemd's C escapes and specifiers, without a shell.
    text = "".join(
        chr(byte) if 32 <= byte < 127 and byte not in (34, 92) else f"\\x{byte:02x}"
        for byte in os.fsencode(value)
    )
    return '"' + text.replace("%", "%%") + '"'


def unit(store: Path, repository: RepositoryId) -> tuple[Path, str]:
    digest = hashlib.sha256(os.fsencode(store)).hexdigest()
    name = "yeokcham-autosaves-" + digest
    arguments = (
        ":" + sys.executable,
        "-m",
        "yeokcham",
        "--profile",
        PROFILE,
        "--store",
        str(store),
        "--repository",
        repository.hex(),
        "service-run",
        "--runtime-dir",
    )
    command = " ".join(_argument(argument) for argument in arguments)
    return store.parent / "auto-saves" / (name + ".service"), (
        "[Unit]\nDescription=Yeokcham automatic private Saves\n\n"
        "[Service]\nType=notify\n"
        f"RuntimeDirectory={name}\nRuntimeDirectoryMode=0700\n"
        f'ExecStart={command} "%t/{name}"\n'
        "Restart=on-failure\nRestartSec=5s\n\n[Install]\nWantedBy=default.target\n"
    )


def _control(*args: str, timeout: float | None = None) -> str:
    try:
        done = subprocess.run(
            ["systemctl", "--user", "--no-pager", "--no-ask-password", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            timeout=timeout,
        )
    except FileNotFoundError as error:
        raise ContentError(
            Code.UNAVAILABLE,
            "systemctl is unavailable; use service-run in a terminal",
        ) from error
    if done.returncode:
        detail = (
            done.stderr.strip()
            or done.stdout.strip()
            or f"systemctl exited {done.returncode}"
        )
        raise ContentError(Code.UNAVAILABLE, detail)
    return done.stdout


def _status(path: Path, *, timeout: float | None = None) -> dict[str, str]:
    output = _control(
        "show",
        "--all",
        "--property=LoadState,UnitFileState,FragmentPath,ActiveState,SubState",
        path.name,
        timeout=timeout,
    )
    fields = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    if (
        not {"LoadState", "UnitFileState", "FragmentPath", "ActiveState", "SubState"}
        <= fields.keys()
    ):
        raise ContentError(
            Code.UNAVAILABLE, "systemctl returned incomplete service state"
        )
    fragment = fields["FragmentPath"]
    if fragment and Path(fragment).resolve() != path:
        raise StoreError(
            "DestinationExists", f"{path.name} is already provided by {fragment}"
        )
    return fields


def installed_service_state(store: Path, repository: RepositoryId) -> str | None:
    """Read the login service state when the user manager can identify our unit."""
    path, _ = unit(store, repository)
    try:
        if path.is_file():
            fields = _status(path, timeout=0.5)
            if fields["LoadState"] == "loaded" and fields["FragmentPath"]:
                return fields["ActiveState"]
    except (OSError, StoreError, ContentError, subprocess.TimeoutExpired):
        # A missing or unresponsive manager must not block workspace status.
        pass
    return None


def _same_definition(path: Path, definition: bytes) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return False
    with os.fdopen(fd, "rb") as source:
        private_stat(source.fileno(), directory=False)
        return source.read(len(definition) + 1) == definition


def _install_definition(path: Path, definition: bytes, active_state: str) -> None:
    _private_directory(path.parent)
    if _same_definition(path, definition):
        return
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staged = Path(temp.name)
        try:
            temp.write(definition)
            temp.flush()
            os.fsync(temp.fileno())
            # a retry after replacing the definition must never see the old runner active
            if active_state not in ("inactive", "failed"):
                _control("stop", path.name)
            os.replace(staged, path)
            with _fd(
                os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
            ) as parent:
                os.fsync(parent)
        finally:
            staged.unlink(missing_ok=True)


def manage(store: Path, repository: RepositoryId, action: str) -> dict[str, object]:
    path, config = unit(store, repository)
    with _fd(os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)) as directory:
        private_stat(directory, directory=True)
        fcntl.flock(directory, fcntl.LOCK_EX if action != "status" else fcntl.LOCK_SH)
        fields = _status(path)
        if action == "enable":
            _install_definition(path, config.encode(), fields["ActiveState"])
            _control("daemon-reload")
            _control("enable", "--now", str(path))
            fields = _status(path)
        elif action == "disable" and fields["LoadState"] != "not-found":
            _control("disable", "--now", path.name)
            fields = _status(path)
    return {
        "status": fields["ActiveState"],
        "enabled": fields["UnitFileState"] in ("enabled", "enabled-runtime"),
        "service": path.name,
        "detail": fields["SubState"],
    }
