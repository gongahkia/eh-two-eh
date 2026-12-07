"""Exercise archive creation, independent recovery and explicit Done-stage purge."""

import base64
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager

import pytest
from test_contextual_cli import invoke, project, result
from yeokcham import archive_limits, cli
from yeokcham.archive_artifact import open_archive
from yeokcham.archive_workflow_store import _extend_archive_tables
from yeokcham.cli_backup import _readback
from yeokcham.governed_workflow_store import GovernedWorkflowStore
from yeokcham.save_reference import SaveReference


@contextmanager
def signer(tmp_path):
    if not all(shutil.which(name) for name in ("ssh-agent", "ssh-add", "ssh-keygen")):
        pytest.skip("OpenSSH agent and key tools unavailable")
    private, socket = tmp_path / "signer", tmp_path / "a.sock"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", private],
        check=True,
        stdin=subprocess.DEVNULL,
    )
    public = base64.b64decode(private.with_suffix(".pub").read_text().split()[1])[
        -32:
    ].hex()
    with subprocess.Popen(
        ["ssh-agent", "-D", "-a", socket],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    ) as agent:
        try:
            until = time.monotonic() + 5
            while (
                not socket.exists()
                and agent.poll() is None
                and time.monotonic() < until
            ):
                time.sleep(0.01)
            assert socket.exists(), "disposable signer did not start"
            subprocess.run(
                ["ssh-add", private],
                env={**os.environ, "SSH_AUTH_SOCK": str(socket)},
                check=True,
                stdin=subprocess.DEVNULL,
                capture_output=True,
            )
            yield socket, public
        finally:
            agent.terminate()
            agent.wait(timeout=10)


def create_options(key_file, socket, public):
    return (
        "--key",
        "archive",
        "--recovery-key",
        str(key_file),
        "--receipt-key",
        public,
        "--signer-socket",
        str(socket),
    )


def recovery_options(created, key_file):
    return (
        "--recovery-key",
        str(key_file),
        "--receipt-key",
        created["receipt_key"],
        "--manifest",
        created["manifest"],
    )


def test_archive_capacity_and_selective_recovery_above_request_limit(
    tmp_path, monkeypatch, capsys
):
    work, _, state = project(tmp_path)
    asset = work / "stock.bin"
    asset.write_bytes(random.Random(836).randbytes(4_096))
    result(work, state, "init")
    result(work, state, "save", "--key", "unchanged")
    archive, key = tmp_path / "archive", tmp_path / "recovery-key"
    with signer(tmp_path) as (socket, public):
        receipt = result(
            work,
            state,
            "backup",
            "create",
            archive,
            *create_options(key, socket, public),
        )
    monkeypatch.chdir(work)
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setattr(archive_limits, "SAVES", 1)
    monkeypatch.setattr(archive_limits, "SAVE_REQUESTS", 1)

    assert cli.main(["backup", "plan", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)["result"]
    assert plan["save_count"] == plan["save_limit"] == 1
    assert plan["save_request_count"] == 2 and plan["blocked"] is None
    with monkeypatch.context() as limit:
        limit.setattr(archive_limits, "OBJECT_BYTES", plan["object_bytes"] - 1)
        assert cli.main(["backup", "plan", "--json"]) == 0
        blocked = json.loads(capsys.readouterr().out)["result"]
        assert cli.main(["backup", "plan"]) == 0
    plan_output = " ".join(capsys.readouterr().out.split())
    assert "Retained Saves: 1 of 1 (0 remaining)" in plan_output
    assert "archive would require selective recovery" in plan_output
    assert "canonical object bytes" in blocked["blocked"]
    assert "Backup would be blocked" in plan_output

    original = asset.read_bytes()
    asset.write_bytes(random.Random(837).randbytes(4_096))
    result(work, state, "save", "--key", "second-binary")
    assert cli.main(["backup", "status"]) == 0
    status = " ".join(capsys.readouterr().out.split())
    assert "Private Save #1 has no verified backup receipt" in status
    assert "new whole-Store backup would exceed the 1-Save archive limit" in status
    assert "fresh request key" not in status

    monkeypatch.chdir(work.parent)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "replacement"))
    pins = recovery_options(receipt, key)
    assert cli.main(["backup", "inventory", str(archive), *pins, "--json"]) == 0
    view = json.loads(capsys.readouterr().out)["result"]
    assert "whole-history recovery limit" in view["whole_history_limit"]
    checkout = work.with_name("recovered")
    assert (
        cli.main(["backup", "recover", str(archive), *pins, "--current", str(checkout)])
        == 0
    )
    assert (checkout / asset.name).read_bytes() == original


def test_save_range_rollover_preserves_exact_receipts_after_a_cut(
    tmp_path, monkeypatch, capsys
):
    work, _, state = project(tmp_path)
    story = work / "story"
    refs = [result(work, state, "init")["reference"]]
    story.write_text("version one\n")
    refs.append(result(work, state, "save")["reference"])
    old, new = tmp_path / "old", tmp_path / "new"
    offline = tmp_path / "offline"
    with signer(tmp_path) as (socket, public):
        sign = create_options(offline, socket, public)[2:]
        first = result(work, state, "backup", "create", old, "--key", "full", *sign)
        for number in (2, 3):
            story.write_text(f"version {number}\n")
            refs.append(result(work, state, "save")["reference"])
        with monkeypatch.context() as small:
            small.chdir(work)
            small.setenv("XDG_STATE_HOME", str(state))
            small.setattr(archive_limits, "SAVES", 2)
            assert cli.main(["backup", "plan", "--json"]) == 0
            assert json.loads(capsys.readouterr().out)["result"]["blocked"]
            assert (
                cli.main(
                    [
                        "backup",
                        "plan",
                        "--from-save",
                        "2",
                        "--through-save",
                        "3",
                        "--json",
                    ]
                )
                == 0
            )
            plan = json.loads(capsys.readouterr().out)["result"]
            assert (
                plan["blocked"] is None
                and plan["save_count"] == plan["unprotected"] == 2
            )
        bounds = ("--from-save", "2", "--through-save", "3")
        options = ("backup", "create", new, "--key", "next", *bounds, *sign)
        cut = """
import os, signal, sys
from yeokcham import archive_artifact
from yeokcham.cli import main
original = archive_artifact._write_stage_file
def interrupted(directory, name, raw, **options):
    original(directory, name, raw, **options)
    if len(name) == 64:
        os.kill(os.getpid(), signal.SIGKILL)
archive_artifact._write_stage_file = interrupted
raise SystemExit(main(sys.argv[1:]))
"""
        killed = subprocess.run(
            [sys.executable, "-B", "-c", cut, *options],
            cwd=work,
            env={**os.environ, "XDG_STATE_HOME": str(state)},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert killed.returncode == -signal.SIGKILL, killed.stderr
        assert not new.exists()
        assert (
            result(work, state, "backup", "status", "--key", "next")["request"]["state"]
            == "Prepared"
        )
        story.write_text("later private version\n")
        result(work, state, "save")
        mismatch = invoke(
            work,
            state,
            "backup",
            "create",
            new,
            "--key",
            "next",
            "--from-save",
            "2",
            "--through-save",
            "4",
            *sign,
            "--json",
            code=1,
        )
        assert json.loads(mismatch.stderr)["code"] == "RequestMismatch"
        second = result(work, state, *options)
        assert result(work, state, *options) == second
        assert second["save_range"]["first"] == 2 and second["save_range"]["last"] == 3
    for number, manifest in [
        (0, first["manifest"]),
        (3, second["manifest"]),
        (4, None),
    ]:
        assert (
            result(work, state, "backup", "status", "--save", str(number))[
                "covering_manifest"
            ]
            == manifest
        )
    fresh = tmp_path / "fresh"
    pins = recovery_options(second, offline)
    catalog = result(tmp_path, fresh, "backup", "inventory", new, *pins)
    assert catalog["save_range"] == second["save_range"]
    assert [row["reference"] for row in catalog["saves"]] == refs[2:]
    inventory = invoke(tmp_path, fresh, "backup", "inventory", new, *pins).stdout
    assert b"Private Save #3 (last in range)" in inventory
    invoke(tmp_path, fresh, "backup", "recover", new, *pins, code=1)
    assert not fresh.exists()
    old_ref = result(
        tmp_path,
        fresh,
        "backup",
        "recover",
        old,
        *recovery_options(first, offline),
        "--save",
        refs[0],
    )
    result(work.parent, fresh, "attach", "first", "--from", old_ref["reference"])
    old.rename(tmp_path / "offline-old")
    opened = result(
        tmp_path,
        fresh,
        "backup",
        "recover",
        new,
        *pins,
        "--current",
        work.with_name("later"),
    )
    assert opened["archive_reference"] == refs[3]
    assert opened["range_archive"] is True
    assert (work.with_name("first") / "story").read_text() == "first\n"
    assert (work.with_name("later") / "story").read_text() == "version 3\n"
    assert story.read_text() == "later private version\n"


def test_incremental_backup_reuses_a_pinned_full_archive_and_recovers(tmp_path):
    work, _, state = project(tmp_path)
    original = random.Random(94271).randbytes(8 * 1024 * 1024)
    (work / "asset.bin").write_bytes(original)
    result(work, state, "init")
    full, delta = tmp_path / "full", tmp_path / "delta"
    offline = tmp_path / "offline"
    offline.mkdir(mode=0o700)
    key = offline / "key"
    with signer(tmp_path) as (socket, public):
        options = create_options(key, socket, public)[2:]
        base = result(
            work, state, "backup", "create", str(full), "--key", "full", *options
        )
        (work / "story").write_bytes(b"a newer private Save\n")
        saved = result(work, state, "save")
        flags = ("--base", str(full), "--base-manifest", base["manifest"])
        command = ("backup", "create", str(delta), "--key", "delta", *options, *flags)
        created = result(work, state, *command)
        assert result(work, state, *command) == created
        assert created["base_manifest"] == base["manifest"]
        assert created["reused_objects"] == base["objects"]
        assert created["new_objects"] > 0
        archive_bytes = lambda path: sum(
            blob.stat().st_size for blob in (path / "blobs").iterdir()
        )
        assert archive_bytes(delta) < archive_bytes(full) / 2
        assert (
            result(work, state, "backup", "status")["covering_manifest"]
            == created["manifest"]
        )

        fresh = tmp_path / "fresh"
        pins = recovery_options(created, key)
        recover = ("backup", "recover", str(delta), *pins)
        missing = invoke(tmp_path, fresh, *recover, "--json", code=1)
        assert (
            b"--base" in missing.stderr and base["manifest"].encode() in missing.stderr
        )
        assert not fresh.exists()
        absent = invoke(
            tmp_path, fresh, *recover, "--base", str(tmp_path / "missing"), code=1
        )
        assert b"Reconnect" in absent.stderr
        wrong = invoke(tmp_path, fresh, *recover, "--base", str(delta), code=1)
        assert b"separate directories" in wrong.stderr
        wrong_base = tmp_path / "wrong-base"
        shutil.copytree(delta, wrong_base)
        wrong = invoke(tmp_path, fresh, *recover, "--base", str(wrong_base), code=1)
        assert b"pinned manifest" in wrong.stderr

        # Prove reused data still has an independently checked dependency.
        with open_archive(full) as artifact:
            original_catalog = _readback(
                artifact,
                manifest=artifact.completion.manifest,
                receipt_key=bytes.fromhex(public),
                key_path=key,
            ).catalog
        largest = max(
            (full / "blobs" / ref.hex() for ref in original_catalog.objects.values()),
            key=lambda blob: blob.stat().st_size,
        )
        held = largest.with_suffix(".offline")
        largest.rename(held)
        blocked = invoke(tmp_path, fresh, *recover, "--base", str(full), code=1)
        assert (
            b"Base archive" in blocked.stderr
            and base["manifest"].encode() in blocked.stderr
        )
        held.rename(largest)

        inventory = result(
            tmp_path,
            fresh,
            "backup",
            "inventory",
            str(delta),
            *pins,
            "--base",
            str(full),
        )
        assert inventory["base_manifest"] == base["manifest"]
        recovered = result(tmp_path, fresh, *recover, "--base", str(full))
        assert len(recovered["saves"]) == 2
        checkout = work.parent / "recovered"
        attached = result(
            tmp_path, fresh, "attach", str(checkout), "--from", recovered["current"][0]
        )
        assert attached["state"] == saved["state"]
        assert (checkout / "story").read_bytes() == b"a newer private Save\n"
        assert (checkout / "asset.bin").read_bytes() == original


def test_backup_replays_and_installs_a_managed_history_from_independent_storage(
    tmp_path,
):
    work, _, state = project(tmp_path)
    result(work, state, "init")
    (work / "story").write_bytes(b"archive exact\n")
    saved = result(work, state, "save", "--key", "edit")
    plan = result(work, state, "backup", "plan")
    assert plan["save_count"] == plan["unprotected"] == 2
    assert plan["blocked"] is None and plan["object_bytes"] > 0
    archive, offline = tmp_path / "archive", tmp_path / "offline"
    offline.mkdir(mode=0o700)
    key_file = offline / "key"
    with signer(tmp_path) as (socket, public):
        options = create_options(key_file, socket, str(tmp_path / "signer.pub"))
        full = """
import errno, sys
from yeokcham import archive_artifact
from yeokcham.cli import main
def out_of_space(*args):
    raise OSError(errno.ENOSPC, "No space left on device")
archive_artifact._write_file = out_of_space
raise SystemExit(main(sys.argv[1:]))
"""
        refused = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                full,
                "backup",
                "create",
                str(archive),
                *options,
                "--json",
            ],
            cwd=work,
            env={**os.environ, "XDG_STATE_HOME": str(state)},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert refused.returncode == 1
        assert json.loads(refused.stderr)["code"] == "StorageFull"
        assert not archive.exists() and not tuple(tmp_path.glob(".yeokcham-backup-*"))
        pending = result(work, state, "backup", "status", "--key", "archive")
        assert pending["request"]["state"] == "Prepared"
        assert pending["covering_manifest"] is None

        during_write = """
import os, signal, sys
from yeokcham import archive_artifact
from yeokcham.cli import main
original = archive_artifact._write_stage_file
def interrupted(directory, name, raw, **options):
    original(directory, name, raw, **options)
    if len(name) == 64:
        os.kill(os.getpid(), signal.SIGKILL)
archive_artifact._write_stage_file = interrupted
main(sys.argv[1:])
"""
        cut_early = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                during_write,
                "backup",
                "create",
                str(archive),
                *options,
            ],
            cwd=work,
            env={**os.environ, "XDG_STATE_HOME": str(state)},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert cut_early.returncode == -signal.SIGKILL, cut_early.stderr
        assert not archive.exists()
        assert len(list(tmp_path.glob(".yeokcham-backup-*/memo/*"))) == 1
        assert not list(tmp_path.glob(".yeokcham-backup-*/archive/blobs/*"))

        during_link = """
import os, signal, sys
from yeokcham import archive_artifact
from yeokcham.cli import main
original = os.link
def interrupted(source, destination, **options):
    original(source, destination, **options)
    if len(source) == len(destination) == 64:
        os.kill(os.getpid(), signal.SIGKILL)
archive_artifact._STAGING_BATCH = 2
os.link = interrupted
raise SystemExit(main(sys.argv[1:]))
"""
        cut_batch = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                during_link,
                "backup",
                "create",
                str(archive),
                *options,
            ],
            cwd=work,
            env={**os.environ, "XDG_STATE_HOME": str(state)},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert cut_batch.returncode == -signal.SIGKILL, cut_batch.stderr
        assert not archive.exists()
        (partially_linked,) = tmp_path.glob(".yeokcham-backup-*/archive/blobs/*")
        assert partially_linked.read_bytes() in [
            path.read_bytes() for path in tmp_path.glob(".yeokcham-backup-*/memo/*")
        ]

        cut = """
import os, signal, sys
from yeokcham import cli_backup
from yeokcham.cli import main
original = cli_backup.write_archive
def interrupted(*args):
    original(*args)
    os.kill(os.getpid(), signal.SIGKILL)
cli_backup.write_archive = interrupted
main(sys.argv[1:])
"""
        worker = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                cut,
                "backup",
                "create",
                str(archive),
                *options,
                "--progress",
            ],
            cwd=work,
            env={**os.environ, "XDG_STATE_HOME": str(state)},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert worker.returncode == -signal.SIGKILL and archive.is_dir(), worker.stderr
        assert re.search(rb"\([1-9][0-9]* reused\)", worker.stderr)
        pending = result(work, state, "backup", "status", "--key", "archive")
        assert (
            pending["request"]["state"] == "Prepared"
            and pending["covering_manifest"] is None
        )
        assert pending["request"]["save"] == 1
        created = result(work, state, "backup", "create", str(archive), *options)
        assert created["receipt_key"] == public
        current = result(work, state, "backup", "status")
        assert (
            current["request"]["state"] == "Verified"
            and current["covering_manifest"] == created["manifest"]
        )
        assert result(work, state, "backup", "plan")["unprotected"] == 0
        repo = SaveReference.parse(saved["reference"]).repository
        store_path = state / "yeokcham-v2/repositories" / repo.hex() / "store"
        with (
            GovernedWorkflowStore.open(store_path, repo) as store,
            store._metadata._transaction("archive-prepare") as db,
        ):
            _extend_archive_tables(db)
        assert result(work, state, "backup", "status") == current
        (work / "story").write_bytes(b"after the archive")
        result(work, state, "save", "--key", "after")
        newer = result(work, state, "backup", "status")
        assert (
            newer["request"]["state"] == "Verified"
            and newer["covering_manifest"] is None
        )
        assert newer["latest_verified"] == {
            "save": 1,
            "state": saved["state"],
            "manifest": created["manifest"],
        }
        historical = result(work, state, "backup", "status", "--save", "1", "--storage")
        assert historical["save"] == 1 and historical["state"] == saved["state"]
        assert historical["covering_manifest"] == created["manifest"]
        assert historical["available_bytes"] >= 0
        assert (
            result(work, state, "backup", "create", str(archive), *options) == created
        )
        other = tmp_path / "other-archive"
        refusal = invoke(work, state, "backup", "create", str(other), *options, code=1)
        assert b"original backup" in refusal.stderr and not other.exists()
    afile = archive / "receipt.cbor"
    assert b"archive exact" not in afile.read_bytes()
    assert key_file.stat().st_mode & 0o777 == 0o600

    fresh = tmp_path / "fresh-state"
    options = recovery_options(created, key_file)
    refused = invoke(
        tmp_path,
        fresh,
        "backup",
        "recover",
        str(archive),
        *options[:-1],
        "00" * 32,
        "--json",
        code=1,
    )
    assert json.loads(refused.stderr)["code"] == "IntegrityFailure"
    assert not fresh.exists()
    absent_key = invoke(
        tmp_path,
        fresh,
        "backup",
        "recover",
        str(archive),
        *recovery_options(created, offline / "missing"),
        "--json",
        code=1,
    )
    assert json.loads(absent_key.stderr)["code"] == "Unavailable"
    assert b"original file" in absent_key.stderr and not fresh.exists()
    recover = ("backup", "recover", str(archive), *options)
    cut = """
import os, signal, sys
from yeokcham import archive_install
from yeokcham.cli import main
from yeokcham.detached_store import DetachedStore

# Simulate a process interrupted by a previous release during linear replay.
read_image = archive_install._read_image
def old_layout(*args, **kwargs):
    kwargs["segmented"] = False
    return read_image(*args, **kwargs)
archive_install._read_image = old_layout

original = DetachedStore._event
commits = 0
def interrupted(self, event):
    global commits
    original(self, event)
    if event == "completion-committed":
        commits += 1
    if commits == 1 and event == "completion-before-commit":
        os.kill(os.getpid(), signal.SIGKILL)
DetachedStore._event = interrupted
raise SystemExit(main(sys.argv[1:]))
"""
    worker = subprocess.run(
        [sys.executable, "-B", "-c", cut, *recover, "--progress", "--json"],
        cwd=tmp_path,
        env={**os.environ, "XDG_STATE_HOME": str(fresh)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert worker.returncode == -signal.SIGKILL, worker.stderr
    assert b"Processed 1/2 Save requests (0 reused)." in worker.stderr
    repository = saved["reference"].split(":")[1]
    stores = fresh / "yeokcham-v2" / "repositories" / repository
    stages = tuple(stores.glob(".yeokcham-archive-resume-*"))
    assert len(stages) == 1 and tuple(stores.iterdir()) == stages

    selective = result(
        tmp_path, tmp_path / "one-save", *recover, "--save", saved["reference"]
    )
    assert selective["reference"].endswith(saved["state"])
    assert tuple(stores.iterdir()) == stages

    completed = invoke(tmp_path, fresh, *recover, "--progress", "--json")
    assert b"Resuming staged history." in completed.stderr
    assert b"Processed 2/2 Save requests (1 reused)." in completed.stderr
    recovered = json.loads(completed.stdout)["result"]
    assert not tuple(stores.glob(".yeokcham-archive-resume-*"))
    assert saved["reference"] in recovered["saves"] and len(recovered["saves"]) == 2
    assert (
        result(tmp_path, fresh, "backup", "recover", str(archive), *options)
        == recovered
    )
    replacement = work.with_name("recovered")
    result(tmp_path, fresh, "attach", str(replacement), "--from", saved["reference"])
    assert (replacement / "story").read_bytes() == b"archive exact\n"


def test_purge_requires_quiescence_and_the_displaced_state_recovers_as_a_save(tmp_path):
    work, _, state = project(tmp_path)
    result(work, state, "init")
    (work / "story").write_bytes(b"second version\n")
    saved = result(work, state, "save", "--key", "second")
    (work / "story").write_bytes(b"displaced private edit")
    preview = result(work, state, "restore", "0", "--key", "back")
    result(work, state, "restore", "--key", "back", "--confirm", preview["confirm"])
    assert (work / "story").read_bytes() == b"first\n"
    archive, offline = tmp_path / "archive", tmp_path / "offline"
    offline.mkdir(mode=0o700)
    key_file = offline / "key"
    with signer(tmp_path) as (socket, public):
        created = result(
            work,
            state,
            "backup",
            "create",
            str(archive),
            *create_options(key_file, socket, public),
        )
    pins = recovery_options(created, key_file)
    purge = (
        "backup",
        "purge",
        str(archive),
        *pins,
        "--archive-key",
        "archive",
        "--key",
        "back",
    )
    invoke(work, state, *purge, code=2)
    retired = result(work, state, *purge, "--confirm-quiesced")
    assert retired["status"] == "Purged"
    assert result(work, state, *purge, "--confirm-quiesced") == retired
    fresh = tmp_path / "fresh-state"
    recovery = (
        "backup",
        "recover",
        str(archive),
        *pins,
        "--operation",
        retired["operation"],
        "--state",
        retired["retained_working_state"],
    )
    recovered = result(tmp_path, fresh, *recovery)
    assert result(tmp_path, fresh, *recovery) == recovered
    dest = work.with_name("rescue")
    result(tmp_path, fresh, "attach", str(dest), "--from", recovered["reference"])
    assert (dest / "story").read_bytes() == b"displaced private edit"
    assert (work / "story").read_bytes() == b"first\n"

    earlier = result(
        tmp_path,
        fresh,
        "backup",
        "recover",
        str(archive),
        *pins,
        "--save",
        saved["reference"],
    )
    copy = work.with_name("older-save")
    result(tmp_path, fresh, "attach", str(copy), "--from", earlier["reference"])
    assert (copy / "story").read_bytes() == b"second version\n"
