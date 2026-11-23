"""Qualify rebind under a new mount identity and real process interruption."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_restore_executor_qualification import REPO, SPACE, attached, stage
from test_restore_symlink_qualification import save_sample
from yeokcham.managed_rebind import (
    ManagedRebindReader,
    ManagedRebindStore,
    RebindPlanId,
)
from yeokcham.object_files import StoreError


def _command(path, *args):
    return [
        sys.executable,
        "-m",
        "yeokcham",
        "--profile",
        "managed-rebind",
        "--store",
        str(path),
        "--repository",
        REPO.hex(),
        *args,
    ]


def _remounted(path, work, runtime):
    def run(*args, rc=0):
        result = subprocess.run(
            _command(path, *args), check=False, capture_output=True, timeout=45
        )
        assert result.returncode == rc, (result.stdout, result.stderr)
        return json.loads(result.stdout or result.stderr)

    def once(rc):
        return run("service-run", "--runtime-dir", str(runtime), "--once", rc=rc)

    assert once(1)["status"] == "Blocked"
    assert run("rebind-status", SPACE.hex())["placement"] == "RecoveryRequired"
    (work / "tracked").write_bytes(b"later")
    key_args = (SPACE.hex(), "--key", "mounted")
    plan = run("rebind-plan", *key_args)
    assert plan["generation"] == 1
    assert once(1)["last_save"] == 0
    assert (
        run("rebind-confirm", *key_args, "--confirm", "00" * 32, rc=1)["code"]
        == "RequestMismatch"
    )
    # A copied marker with the same bytes is not the enrolled object.
    marker = work / ".yeokcham-v2" / "attachment.cbor"
    displaced = work.parent / "original-marker"
    marker.rename(displaced)
    marker.write_bytes(displaced.read_bytes())
    marker.chmod(0o400)
    confirm = (*key_args, "--confirm", plan["confirm"])
    assert run("rebind-confirm", *confirm, rc=1)["code"] == "RecoveryRequired"
    marker.rename(work.parent / "foreign-marker")
    displaced.rename(marker)

    for boundary in ("before-commit", "committed"):
        result = subprocess.run(
            [
                sys.executable,
                __file__,
                "interrupt",
                str(path),
                plan["confirm"],
                boundary,
            ],
            capture_output=True,
            check=False,
            timeout=45,
        )
        assert result.returncode == 83, (result.stdout, result.stderr)
        if boundary == "before-commit":
            retained = once(1)
            assert retained.get("last_save") == 0, retained
    done = run("rebind-confirm", *confirm)
    assert done == {"status": "Rebound", "confirm": plan["confirm"], "generation": 1}
    assert once(0)["last_save"] == 1
    assert run("rebind-status", SPACE.hex()) == {
        "enrolled": True,
        "generation": 1,
        "confirm": plan["confirm"],
        "placement": "MatchingDestination",
    }
    assert run("rebind-confirm", *confirm) == done
    with ManagedRebindReader.open(path, REPO) as reader:
        old, new = reader.history(SPACE)
        for saved, expected in ((old, b"first"), (new, b"later")):
            tree = reader.read_snapshot(saved.identity, max_file_bytes=100)
            assert tree[(b"tracked",)].data == expected


def test_rebind_across_mount_namespace(tmp_path):
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        pytest.skip("mount namespace fixture requires bubblewrap")
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    with attached(tmp_path, store_type=ManagedRebindStore) as (
        store,
        path,
        work,
        receipt,
    ):
        assert store.enroll_rebind(SPACE) == receipt.seal
        assert store.enroll_rebind(SPACE) == receipt.seal
        (work / "tracked").write_bytes(b"first")
        store.register_managed(SPACE)
        assert store.reconcile_managed(SPACE).last_capture.identity.sequence == 0
    result = subprocess.run(
        [
            bwrap,
            "--dev-bind",
            "/",
            "/",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--tmpfs",
            "/run",
            "--new-session",
            "--",
            sys.executable,
            __file__,
            "remounted",
            str(path),
            str(work),
            str(runtime),
        ],
        capture_output=True,
        timeout=160,
        check=False,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_pending_restore_blocks_a_rebind_plan(tmp_path):
    with attached(tmp_path, store_type=ManagedRebindStore) as (
        store,
        path,
        work,
        receipt,
    ):
        store.enroll_rebind(SPACE)
        (work / "file").write_bytes(b"target")
        target = save_sample(store, work, tmp_path / "target", b"target")
        (work / "file").write_bytes(b"current")
        save_sample(store, work, tmp_path / "current", b"current")
        operation = stage(store, path, work, receipt, target)
        operation.prepare()
        with pytest.raises(StoreError, match="Prepared restore"):
            store.plan_rebind(SPACE, b"pending")
        assert (work / "file").read_bytes() == b"current"


if __name__ == "__main__":
    if sys.argv[1] == "remounted":
        _remounted(*map(Path, sys.argv[2:]))
    else:
        _, _, path_arg, plan_id, boundary = sys.argv
        with ManagedRebindStore.open(Path(path_arg), REPO) as interrupted:

            def stop(event):
                if event == f"rebind-activation-{boundary}":
                    os._exit(83)

            interrupted._metadata.fault = stop
            interrupted.confirm_rebind(
                SPACE, b"mounted", RebindPlanId.from_hex(plan_id)
            )
