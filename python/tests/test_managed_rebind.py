"""Qualify rebind under a new mount identity and real process interruption."""

import json
import os
import select
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_restore_executor_qualification import REPO, SPACE, attached, stage
from test_restore_symlink_qualification import save_sample
from yeokcham import _attachment_linux as native
from yeokcham import codec
from yeokcham.managed_rebind import (
    ManagedRebindReader,
    ManagedRebindStore,
    RebindPlanId,
    ReboundRestoreReader,
    ReboundRestoreStore,
)
from yeokcham.object_files import StoreError
from yeokcham.restore_staged_plan import decode_observation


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


def _rebound_command(path, *args):
    cmd = _command(path, *args)
    cmd[4] = "managed-rebind-restore"
    return cmd


def _namespace(bwrap, phase, *arguments):
    return [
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
        phase,
        *(str(value) for value in arguments),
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
    assert (
        run("save", SPACE.hex(), "--key", "manual", rc=1)["code"] == "RecoveryRequired"
    )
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
    (work / "tracked").write_bytes(b"explicit Save")
    (work / ".yeokchamignore").write_bytes(b"*.tmp\n")
    (work / "scratch.tmp").write_bytes(b"private scratch")
    saved = run("save", SPACE.hex(), "--key", "manual")
    assert saved["status"] == "Saved"
    (work / "tracked").write_bytes(b"uncommitted")
    assert run("save", SPACE.hex(), "--key", "manual") == saved
    assert (work / "tracked").read_bytes() == b"uncommitted"
    with ManagedRebindReader.open(path, REPO) as reader:
        old, new, explicit = reader.history(SPACE)
        assert explicit.identity.sequence == saved["save"]
        latest = reader.read_snapshot(explicit.identity, max_file_bytes=100)
        assert latest[(b"tracked",)].data == b"explicit Save"
        assert (b"scratch.tmp",) not in latest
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
        _namespace(bwrap, "remounted", path, work, runtime),
        capture_output=True,
        timeout=160,
        check=False,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def _change_boot(monkeypatch):
    original = native.boot_id()
    successor = bytes([original[0] ^ 1]) + original[1:]
    monkeypatch.setattr(native, "boot_id", lambda: successor)
    return successor


def test_automatic_save_resumes_after_boot_with_one_durable_rebind(
    tmp_path, monkeypatch
):
    with attached(tmp_path, store_type=ReboundRestoreStore) as (store, path, work, _):
        store.enroll_rebind(SPACE)
        member = work / "file"
        member.write_bytes(b"before reboot")
        store.register_managed(SPACE)
        assert store.reconcile_managed(SPACE).last_capture.identity.sequence == 0
        member.write_bytes(b"after reboot")
        boot = _change_boot(monkeypatch)

        for boundary in ("before-commit", "committed"):

            def interrupt(event, boundary=boundary):
                if event == f"rebind-activation-{boundary}":
                    raise OSError("interrupted rebind")

            with monkeypatch.context() as fault:
                fault.setattr(store._metadata, "fault", interrupt)
                if boundary == "before-commit":
                    assert store.reconcile_managed(SPACE).failure[0] == "StorageIO"
                else:
                    with pytest.raises(StoreError, match="UncertainCommit"):
                        store.reconcile_managed(SPACE)
            with ReboundRestoreReader.open(path, REPO) as reader:
                active = reader.inspect_rebind(SPACE).active
                assert (active is not None) == (boundary == "committed")
                assert len(reader.history(SPACE)) == 1

        status = store.reconcile_managed(SPACE)
        assert status.failure is None
        latest = status.last_capture.identity
        assert latest.sequence == 1
        assert store.reconcile_managed(SPACE).last_capture.identity == latest
        with ReboundRestoreReader.open(path, REPO) as reader:
            placement = reader.inspect_rebind(SPACE)
            assert placement.active == active
            assert active.generation == 1 and active.scope[0] == boot
            assert placement.placement is native.Placement.DESTINATION
            tree = reader.read_snapshot(latest, max_file_bytes=100)
            assert tree[(b"file",)].data == b"after reboot"


@pytest.mark.parametrize("refusal", ["no enrollment", "marker", "volume", "paused"])
def test_automatic_reboot_requires_exact_enrolled_placement(
    tmp_path, monkeypatch, refusal
):
    with attached(tmp_path, store_type=ManagedRebindStore) as (store, path, work, _):
        if refusal != "no enrollment":
            store.enroll_rebind(SPACE)
        member = work / "file"
        member.write_bytes(b"before reboot")
        store.register_managed(SPACE)
        assert store.reconcile_managed(SPACE).last_capture.identity.sequence == 0
        if refusal == "paused":
            store.pause_managed(SPACE, True)
        elif refusal == "marker":
            marker = work / ".yeokcham-v2" / "attachment.cbor"
            original = work.parent / "original-marker"
            marker.rename(original)
            marker.write_bytes(original.read_bytes())
            marker.chmod(0o400)
        elif refusal == "volume":
            monkeypatch.setattr(
                native, "stable_volume", lambda *fds: (b"f" * 16, b"s" * 16)
            )

        member.write_bytes(b"after reboot")
        _change_boot(monkeypatch)
        status = store.reconcile_managed(SPACE)
        assert status.last_capture.identity.sequence == 0
        if refusal == "paused":
            assert status.paused and status.failure is None
        else:
            assert status.failure[0] == "RecoveryRequired"
        with ManagedRebindReader.open(path, REPO) as reader:
            assert reader.inspect_rebind(SPACE).active is None
            assert len(reader.history(SPACE)) == 1


def test_pending_restore_blocks_a_rebind_plan(tmp_path, monkeypatch):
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
        store.register_managed(SPACE)
        _change_boot(monkeypatch)
        status = store.reconcile_managed(SPACE)
        assert status.failure[0] == "Busy"
        with ManagedRebindReader.open(path, REPO) as reader:
            assert reader.inspect_rebind(SPACE).active is None
        assert (work / "file").read_bytes() == b"current"


def test_changed_boot_identity_requires_new_confirmation_for_explicit_save(
    tmp_path, monkeypatch
):
    with attached(tmp_path, store_type=ManagedRebindStore) as (store, _, work, _):
        store.enroll_rebind(SPACE)
        member = work / "file"
        member.write_bytes(b"before boot change")
        first = store.save_attached(SPACE, b"original")
        member.write_bytes(b"after boot change")

        def interrupt(event):
            if event == "pending-committed":
                raise OSError("interrupted after Save request commit")

        with monkeypatch.context() as fault:
            fault.setattr(store._metadata, "fault", interrupt)
            with pytest.raises(StoreError, match="UncertainCommit"):
                store.save_attached(SPACE, b"later")
        _change_boot(monkeypatch)

        with pytest.raises(StoreError, match="attachment boot changed"):
            store.save_attached(SPACE, b"later")
        assert store.save_attached(SPACE, b"original") == first
        planned = store.plan_rebind(SPACE, b"new boot")
        assert store.confirm_rebind(SPACE, b"new boot", planned.identity) == planned
        member.write_bytes(b"different unsaved bytes")
        with pytest.raises(StoreError, match="same key has different frozen arguments"):
            store.save_attached(SPACE, b"later")
        member.write_bytes(b"after boot change")
        latest = store.save_attached(SPACE, b"later")
        assert latest.capture.sequence == first.capture.sequence + 1
        assert latest.snapshot != first.snapshot


def _await(child):
    assert child.stdout is not None
    assert select.select([child.stdout], [], [], 40)[0], "namespace fixture timed out"
    line = child.stdout.readline()
    assert line, "namespace fixture exited before reply"
    return line.strip()


def test_restore_takes_ownership_after_preview_then_competing_confirms(tmp_path):
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        pytest.skip("mount namespace fixture requires bubblewrap")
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
        with subprocess.Popen(
            _namespace(bwrap, "race", path),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as child:
            assert child.stdin is not None
            try:
                assert _await(child) == b"planned"
                restore = stage(store, path, work, receipt, target)
                prepared = restore.prepare()
                child.stdin.write(b"prepared\n")
                child.stdin.flush()
                assert _await(child) == b"refused"
                cancelled = store.cancel_restore(
                    SPACE,
                    key=restore.key,
                    expected_serial=prepared.operation.progress.serial,
                )
                assert cancelled.receipt is not None
                child.stdin.write(b"cancelled\n")
                child.stdin.flush()
                assert _await(child) == b"one activation"
                assert child.wait(timeout=20) == 0
                with pytest.raises(StoreError, match="restricts restore to copy-out"):
                    store.record_plan(
                        expected=store.workspace(SPACE),
                        attachment=receipt,
                        target=target.capture,
                        target_state=target.snapshot,
                        key=b"obsolete-namespace",
                    )
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=20)
        assert (work / "file").read_bytes() == b"current"


def test_restore_uses_the_confirmed_successor_and_fences_the_old_plan(tmp_path):
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        pytest.skip("mount namespace fixture requires bubblewrap")
    with attached(tmp_path, store_type=ReboundRestoreStore) as (
        store,
        path,
        work,
        receipt,
    ):
        store.enroll_rebind(SPACE)
        file = work / "file"
        file.write_bytes(b"target")
        target = save_sample(store, work, tmp_path / "target", b"target")
        file.write_bytes(b"before prior restore")
        save_sample(store, work, tmp_path / "prior", b"before prior restore")
        finished = stage(store, path, work, receipt, target, b"finished")
        finished.prepare()
        serial = finished.apply_all()
        finished.materialize(serial)
        finished.commit(serial + 1)
        finished.complete(serial + 2)
        file.write_bytes(b"current")
        source = save_sample(store, work, tmp_path / "current", b"current")
        previous = stage(store, path, work, receipt, target, b"obsolete")
        assert previous.operation.plan.intent.rebind is None
    result = subprocess.run(
        _namespace(
            bwrap,
            "restore-bound",
            path,
            work,
            target.capture.sequence,
            source.capture.sequence,
            previous.staged.identity.hex(),
            finished.staged.identity.hex(),
        ),
        capture_output=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert file.read_bytes() == b"target"


def _restore_bound(path, work, target, source, previous, finished):
    def run(*arguments, rc=0):
        result = subprocess.run(
            _rebound_command(path, *arguments),
            capture_output=True,
            timeout=55,
            check=False,
        )
        assert result.returncode == rc, (result.stdout, result.stderr)
        return json.loads(result.stdout or result.stderr)

    space = SPACE.hex()
    candidate = run("rebind-plan", space, "--key", "mount")
    run("rebind-confirm", space, "--key", "mount", "--confirm", candidate["confirm"])
    recorded = run("restore-status", space, "--key", "finished")
    assert recorded["status"] == "Done"
    assert run("restore", space, "--key", "finished", "--confirm", finished) == recorded
    assert run("restore-status", space, "--key", "obsolete")["serial"] == 0
    stale = run("restore", space, "--key", "obsolete", "--confirm", previous, rc=1)
    assert stale["code"] == "Stale", stale
    assert (work / "file").read_bytes() == b"current"
    plan = run("restore-plan", space, "--key", "new", "--save", target)
    with ReboundRestoreReader.open(path, REPO) as reader:
        old = reader.inspect_plan(SPACE, b"obsolete")
        current = reader.inspect_plan(SPACE, b"new")
        assert old.intent.source == current.intent.source
        assert old.intent.source.sequence == int(source)
        assert old.intent.target == current.intent.target
        assert old.identity != current.identity
        assert current.intent.rebind.hex() == candidate["confirm"]
        staged = reader.inspect_staged(SPACE, b"new")
        wire = codec.decode(staged.observation)
        assert wire[:2] == [2, 2]
        assert wire[11][0][0] == [b"file"]
        assert len(wire[11][0][1][0]) == 2
        decoded = decode_observation(staged.observation, compact=True)
        assert len(decoded[11][0][1][0]) == 8
    done = run("restore", space, "--key", "new", "--confirm", plan["confirm"])
    assert done["status"] == "Done"
    assert run("restore", space, "--key", "new", "--confirm", plan["confirm"]) == done
    assert run("history", space)["cursor"] == int(target)
    assert (work / "file").read_bytes() == b"target"


def _race(path):
    with ManagedRebindStore.open(path, REPO) as store:
        plans = [(key, store.plan_rebind(SPACE, key)) for key in (b"a", b"b")]
    print("planned", flush=True)
    assert sys.stdin.readline().strip() == "prepared"
    key, plan = plans[0]
    with ManagedRebindStore.open(path, REPO) as store:
        with pytest.raises(StoreError, match="Prepared restore"):
            store.confirm_rebind(SPACE, key, plan.identity)
        with pytest.raises(StoreError, match="Prepared restore"):
            store.save_attached(SPACE, b"must not observe a Prepared tree")
    print("refused", flush=True)
    assert sys.stdin.readline().strip() == "cancelled"

    def confirm(entry):
        key, plan = entry
        with ManagedRebindStore.open(path, REPO, timeout=5) as store:
            try:
                return store.confirm_rebind(SPACE, key, plan.identity)
            except StoreError as error:
                assert error.code == "Stale"
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        (chosen,) = [
            result for result in pool.map(confirm, plans) if result is not None
        ]
    with ManagedRebindReader.open(path, REPO) as reader:
        assert reader.inspect_rebind(SPACE).active == chosen
    print("one activation", flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "remounted":
        _remounted(*map(Path, sys.argv[2:]))
    elif sys.argv[1] == "race":
        _race(Path(sys.argv[2]))
    elif sys.argv[1] == "restore-bound":
        _restore_bound(Path(sys.argv[2]), Path(sys.argv[3]), *sys.argv[4:])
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
