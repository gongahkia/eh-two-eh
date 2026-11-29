"""Check ownership and byte preservation across two disposable Btrfs boots."""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

from yeokcham.attachment_control import AttachmentToken
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.managed_rebind import ReboundRestoreReader, ReboundRestoreStore
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
from yeokcham.restore_applying_store import _confirmation
from yeokcham.restore_recovery_control import RecoveryConfirmation
from yeokcham.restore_retention_store import RetainedRole

REPOSITORY = RepositoryId(b"r" * 32)
SPACE = WorkspaceId(b"s" * 16)


def _interrupt(fixture: Path, kind: str) -> None:
    if kind in ("restore", "restore-pre", "safety"):
        store = ReboundRestoreStore.open(fixture / "restore", REPOSITORY)
        event = (
            "restore-action-before-rename"
            if kind == "restore-pre"
            else "restore-action-stage-synced"
        )
    else:
        store = ReferenceWorkflowStore.open(fixture / "adopt", REPOSITORY)
        event = {
            "adopt-claim": "attachment-claim-committed",
            "adopt-sealed": "attachment-seal-committed",
            "adopt-published": "attachment-adoption-published",
        }[kind]

    def stop(current: str) -> None:
        if current == event:
            os.kill(os.getpid(), signal.SIGKILL)

    with store:
        store._metadata.fault = stop
        if kind in ("restore", "restore-pre", "safety"):
            with ReboundRestoreReader.open(fixture / "restore", REPOSITORY) as reader:
                active = reader.inspect_application(SPACE, b"restore")
                assert active is not None
            store.apply_next(
                SPACE, key=b"restore", expected_serial=active.operation.progress.serial
            )
        else:
            assert isinstance(store, ReferenceWorkflowStore)
            store.register_workspace(SPACE)
            store.adopt(
                SPACE,
                parent=fixture / "live",
                leaf=b"existing",
                staging=fixture / "adopt-stage",
                key=b"adopt",
                token=AttachmentToken(SPACE.raw),
            )


def probe(
    root: Path,
    *,
    adoption_cut: str = "published",
    prepared_only: bool = False,
    resume_applying: bool = False,
    applying_pre: bool = False,
    restore_safety: bool = False,
    interrupt_safety: bool = False,
    replan_safety: bool = False,
) -> None:
    if root == Path("/home") or not root.is_relative_to("/home"):
        raise ValueError("fixture must be a disposable directory below /home")
    member = root / "live" / "work" / "tracked"
    original = root / "live" / "existing" / "original"
    seal = original.parent / ".yeokcham-v2" / "attachment.cbor"
    staged_seal = root / "adopt-stage" / SPACE.hex() / "attachment.cbor"
    pending_seal = staged_seal if adoption_cut == "sealed" else seal
    marker = root / "boot-phase"
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()

    def run(kind, *arguments, rc=0):
        profile = (
            "managed-rebind-restore" if kind == "restore" else "reference-workflow"
        )
        child = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "yeokcham",
                "--profile",
                profile,
                "--store",
                str(root / kind),
                "--repository",
                REPOSITORY.hex(),
                *map(str, arguments),
            ],
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert child.returncode == rc, (arguments, child.stdout, child.stderr)
        return json.loads(child.stdout or child.stderr)

    def cut(kind):
        child = subprocess.run(
            [sys.executable, "-B", __file__, str(root), kind],
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert child.returncode == -signal.SIGKILL, (child.stdout, child.stderr)

    def publish_safety(serial):
        with (
            ReboundRestoreReader.open(root / "restore", REPOSITORY) as reader,
            ReboundRestoreStore.open(root / "restore", REPOSITORY) as store,
        ):
            draft = reader.inspect_recovery_intent(SPACE, b"restore", serial)
            assert draft is not None
            intent = draft.intent
            started = store.begin_recovery(
                SPACE,
                key=b"restore",
                expected_serial=serial,
                confirmation=RecoveryConfirmation(
                    intent.operation, intent.generation, intent.identity, intent.nonce
                ),
            )
            store.publish_safety_stage(
                SPACE, key=b"restore", expected_serial=started.operation.progress.serial
            )

    adopt = (
        "attach",
        SPACE.hex(),
        "--adopt",
        "--parent",
        root / "live",
        "--leaf",
        "existing",
        "--staging",
        root / "adopt-stage",
        "--key",
        "adopt",
        "--token",
        SPACE.hex(),
    )
    if not marker.exists():
        root.mkdir(mode=0o700)
        for name in ("live", "stage", "adopt-stage", "live/existing"):
            (root / name).mkdir(mode=0o700)
        run("restore", "init")
        run(
            "restore",
            "attach",
            SPACE.hex(),
            "--parent",
            root / "live",
            "--staging",
            root / "stage",
            "--leaf",
            "work",
            "--key",
            "attach",
            "--token",
            SPACE.hex(),
        )
        run("restore", "rebind-enroll", SPACE.hex())
        member.write_bytes(b"target")
        target = run("restore", "save", SPACE.hex(), "--key", "target")
        member.write_bytes(b"working")
        current = run("restore", "save", SPACE.hex(), "--key", "working")
        member.write_bytes(b"work written after the last Save")
        preview = run(
            "restore",
            "restore-plan",
            SPACE.hex(),
            "--key",
            "restore",
            "--save",
            target["save"],
        )
        with (
            ReboundRestoreReader.open(root / "restore", REPOSITORY) as reader,
            ReboundRestoreStore.open(root / "restore", REPOSITORY) as store,
        ):
            staged = reader.inspect_staged(SPACE, b"restore")
            assert staged is not None
            prepared = store.prepare_restore(
                SPACE, key=b"restore", expected_serial=0, plan=staged.identity
            )
            if not prepared_only:
                store.begin_applying(
                    SPACE,
                    key=b"restore",
                    confirmation=_confirmation(prepared),
                    expected_serial=1,
                )
        if prepared_only:
            marker.write_text(
                json.dumps(
                    {
                        "boot": boot,
                        "inode": member.stat().st_ino,
                        "save": current["save"],
                        "reserved": prepared.reserved_sequence,
                    }
                )
            )
            print("PREPARED_BOOT_FIXTURE_READY", boot, flush=True)
            return
        cut("restore-pre" if applying_pre else "restore")
        pending = run("restore", "restore-status", SPACE.hex(), "--key", "restore")
        assert pending["status"] == "applying" and pending["serial"] == 2
        slot = (
            root / "restore" / "staging" / "restore" / pending["operation"] / "0" / "0"
        )
        originals = b"work written after the last Save"
        assert member.read_bytes() == (originals if applying_pre else b"target")
        assert slot.read_bytes() == (b"target" if applying_pre else originals)
        original.write_bytes(b"existing private bytes")
        run("adopt", "init")
        cut("adopt-" + adoption_cut)
        marker.write_text(
            json.dumps(
                {
                    "boot": boot,
                    "slot": str(slot),
                    "live_inode": member.stat().st_ino,
                    "slot_inode": slot.stat().st_ino,
                    "confirm": preview["confirm"],
                    "save": current["save"],
                    "inode": original.stat().st_ino,
                    "seal": None
                    if adoption_cut == "claim"
                    else pending_seal.read_bytes().hex(),
                }
            )
        )
        print("INTERRUPTED_BOOT_FIXTURES_READY", boot, flush=True)
        return

    saved = json.loads(marker.read_text())
    assert saved["boot"] != boot, (saved["boot"], boot)
    if interrupt_safety and saved.get("safety_boot") is not None:
        assert boot != saved["safety_boot"]
        slot = Path(saved["slot"])
        numbered = slot.parent.parent / "1" / "0"
        if replan_safety and saved.get("replan_boot") is None:
            current = run("restore", "restore-status", SPACE.hex(), "--key", "restore")
            with ReboundRestoreStore.open(root / "restore", REPOSITORY) as store:
                paused = store.pause_recovery(
                    SPACE, key=b"restore", expected_serial=current["serial"]
                )
            serial = paused.progress.serial
            member.write_bytes(b"later private edit")
            plan_args = (
                "restore-recovery-plan",
                SPACE.hex(),
                "--key",
                "restore",
                "--serial",
                serial,
                "--mode",
                "restore-safety",
            )
            parked = numbered.parent.parent / "fixture-original"
            numbered.rename(parked)
            numbered.write_bytes(parked.read_bytes())
            assert run("restore", *plan_args, rc=1)["code"] == "RecoveryRequired"
            assert numbered.read_bytes() == parked.read_bytes() == b"target"
            numbered.unlink()
            parked.rename(numbered)
            second = run("restore", *plan_args)
            assert second["generation"] == 2
            second_displaced_inode = member.stat().st_ino
            publish_safety(serial)
            cut("safety")
            saved.update(
                replan_boot=boot,
                pause_serial=serial,
                safety_confirm=second["confirm"],
                restored_inode=member.stat().st_ino,
                second_displaced_inode=second_displaced_inode,
            )
            marker.write_text(json.dumps(saved))
            print("REPLANNED_SAFETY_MOVE_READY", boot, flush=True)
            return
        args = (
            "restore-recover",
            SPACE.hex(),
            "--key",
            "restore",
            "--serial",
            saved["pause_serial"],
            "--confirm",
            saved["safety_confirm"],
        )
        done = run("restore", *args)
        assert done["status"] == "Done" and run("restore", *args) == done
        assert member.stat().st_ino == saved["restored_inode"]
        assert (
            member.read_bytes()
            == slot.read_bytes()
            == b"work written after the last Save"
        )
        assert numbered.stat().st_ino == saved["displaced_inode"]
        assert numbered.read_bytes() == b"target"
        if replan_safety:
            assert boot != saved["replan_boot"]
            second_displaced = slot.parent.parent / "2" / "0"
            assert second_displaced.read_bytes() == b"later private edit"
            assert second_displaced.stat().st_ino == saved["second_displaced_inode"]
            print("REPLANNED_SAFETY_MOVE_COMPLETED", boot, flush=True)
        print(
            "INTERRUPTED_SAFETY_MOVE_COMPLETED",
            saved["boot"],
            saved["safety_boot"],
            boot,
            flush=True,
        )
        return
    if prepared_only:
        pending = run("restore", "restore-status", SPACE.hex(), "--key", "restore")
        assert pending["status"] == "prepared" and pending["serial"] == 1
        slot = (
            root / "restore" / "staging" / "restore" / pending["operation"] / "0" / "0"
        )
        assert slot.read_bytes() == b"target"
        refused = run("restore", "rebind-plan", SPACE.hex(), "--key", "blocked", rc=1)
        assert refused["code"] == "Busy"
        cancel = ("restore-cancel", SPACE.hex(), "--key", "restore", "--serial", 1)
        result = run("restore", *cancel)
        assert result["status"] == "cancelled" and run("restore", *cancel) == result
        assert member.stat().st_ino == saved["inode"]
        assert member.read_bytes() == b"work written after the last Save"
        assert slot.read_bytes() == b"target"
        assert run("restore", "history", SPACE.hex())["cursor"] == saved["save"]
        rebind = run("restore", "rebind-plan", SPACE.hex(), "--key", "after-cancel")
        run(
            "restore",
            "rebind-confirm",
            SPACE.hex(),
            "--key",
            "after-cancel",
            "--confirm",
            rebind["confirm"],
        )
        assert (
            run("restore", "save", SPACE.hex(), "--key", "after-cancel")["save"]
            == saved["reserved"] + 1
        )
        print(
            "CROSS_BOOT_PREPARED_CANCELLATION_COMPLETED",
            saved["boot"],
            boot,
            flush=True,
        )
        return
    slot = Path(saved["slot"])
    restore = (
        "restore",
        SPACE.hex(),
        "--key",
        "restore",
        "--confirm",
        saved["confirm"],
    )
    if applying_pre:
        assert member.stat().st_ino == saved["live_inode"]
        assert slot.stat().st_ino == saved["slot_inode"]
        done = run("restore", *restore)
        assert done["status"] == "Done" and run("restore", *restore) == done
        assert member.stat().st_ino == saved["slot_inode"]
        assert slot.stat().st_ino == saved["live_inode"]
        assert member.read_bytes() == b"target"
        assert slot.read_bytes() == b"work written after the last Save"
        print("CROSS_BOOT_APPLYING_PRE_PAIR_COMPLETED", saved["boot"], boot, flush=True)
        return
    displaced = slot.parent.parent / "displaced-for-check"
    slot.rename(displaced)
    slot.write_bytes(displaced.read_bytes())
    assert slot.stat().st_ino != displaced.stat().st_ino
    if resume_applying:
        installed = member.stat().st_ino
        original = displaced.stat().st_ino
        result = run("restore", *restore, rc=1)
        assert result["status"] == "paused", result
        assert run("restore", "history", SPACE.hex())["cursor"] == saved["save"]
        resume = (
            "restore-resume",
            SPACE.hex(),
            "--key",
            "restore",
            "--serial",
            result["serial"],
        )
        assert run("restore", *resume, rc=1)["code"] == "RecoveryRequired"
        assert slot.read_bytes() == displaced.read_bytes()
        slot.unlink()
        displaced.rename(slot)
        done = run("restore", *resume)
        assert done["status"] == "Done" and run("restore", *restore) == done
        assert member.stat().st_ino == installed and slot.stat().st_ino == original
        assert member.read_bytes() == b"target"
        assert slot.read_bytes() == b"work written after the last Save"
        assert run("restore", "history", SPACE.hex())["cursor"] != saved["save"]
        print("CROSS_BOOT_APPLYING_COMPLETED", saved["boot"], boot, flush=True)
        return
    result = run(
        "restore",
        *restore,
        rc=1,
    )
    assert result["status"] == "paused", result
    refused = run("restore", "rebind-plan", SPACE.hex(), "--key", "blocked", rc=1)
    assert refused["code"] == "Busy", refused
    assert run("restore", "history", SPACE.hex())["cursor"] == saved["save"]
    with ReboundRestoreReader.open(root / "restore", REPOSITORY) as reader:
        (checkpoint,) = reader.retention_history(SPACE, b"restore")
        for role, expected in (
            (RetainedRole.BASELINE, b"working"),
            (RetainedRole.TARGET, b"target"),
            (RetainedRole.WORKING, b"work written after the last Save"),
        ):
            tree = reader.read_retained_state(
                SPACE, b"restore", checkpoint.capture_key, role, max_file_bytes=128
            )
            assert tree[(b"tracked",)].data == expected
    destination = root / "live" / "acknowledged"
    copy = run(
        "restore",
        "copy-out-plan",
        SPACE.hex(),
        "--key",
        "acknowledged",
        "--save",
        saved["save"],
        "--destination",
        destination,
    )
    copy_args = (
        "copy-out",
        SPACE.hex(),
        "--key",
        "acknowledged",
        "--plan",
        copy["plan"],
    )
    receipt = run("restore", *copy_args)
    assert receipt["status"] == "Done" and run("restore", *copy_args) == receipt
    assert (destination / "tracked").read_bytes() == b"working"
    assert member.read_bytes() == b"target"
    assert slot.read_bytes() == b"work written after the last Save"
    plan_args = (
        "restore-recovery-plan",
        SPACE.hex(),
        "--key",
        "restore",
        "--serial",
        result["serial"],
        "--mode",
        "restore-safety" if restore_safety else "keep-current",
    )
    assert run("restore", *plan_args, rc=1)["code"] == "RecoveryRequired"
    assert slot.read_bytes() == displaced.read_bytes()
    slot.unlink()
    displaced.rename(slot)
    recovery = run("restore", *plan_args)
    recover_args = (
        "restore-recover",
        SPACE.hex(),
        "--key",
        "restore",
        "--serial",
        result["serial"],
        "--confirm",
        recovery["confirm"],
    )
    installed = member.stat().st_ino
    if interrupt_safety:
        publish_safety(result["serial"])
        cut("safety")
        numbered = slot.parent.parent / "1" / "0"
        assert member.read_bytes() == b"work written after the last Save"
        assert numbered.stat().st_ino == installed
        saved.update(
            safety_boot=boot,
            pause_serial=result["serial"],
            safety_confirm=recovery["confirm"],
            restored_inode=member.stat().st_ino,
            displaced_inode=installed,
        )
        marker.write_text(json.dumps(saved))
        print("INTERRUPTED_SAFETY_MOVE_READY", boot, flush=True)
        return
    recovered = run("restore", *recover_args)
    assert recovered["status"] == "Done"
    assert run("restore", *recover_args) == recovered
    if restore_safety:
        assert member.read_bytes() == b"work written after the last Save"
        numbered = slot.parent.parent / "1" / "0"
        assert numbered.stat().st_ino == installed
        assert numbered.read_bytes() == b"target"
    else:
        assert member.read_bytes() == b"target"
    assert slot.read_bytes() == b"work written after the last Save"
    assert run("restore", "history", SPACE.hex())["cursor"] != saved["save"]
    rebind = run("restore", "rebind-plan", SPACE.hex(), "--key", "after-recovery")
    run(
        "restore",
        "rebind-confirm",
        SPACE.hex(),
        "--key",
        "after-recovery",
        "--confirm",
        rebind["confirm"],
    )
    if restore_safety:
        print("CROSS_BOOT_RESTORE_SAFETY_COMPLETED", saved["boot"], boot, flush=True)
        return
    assert (
        run("adopt", "save", SPACE.hex(), "--key", "blocked", rc=1)["code"]
        == "RecoveryRequired"
    )
    original.write_bytes(b"intervening edit")
    assert run("adopt", *adopt, rc=1)["code"] == "RecoveryRequired"
    assert original.read_bytes() == b"intervening edit"
    if saved["seal"] is not None:
        assert pending_seal.read_bytes().hex() == saved["seal"]
    original.write_bytes(b"existing private bytes")
    if adoption_cut == "claim":
        staged_seal.parent.mkdir(mode=0o700)
        staged_seal.write_bytes(b"unknown unsealed stage")
        assert run("adopt", *adopt, rc=1)["code"] == "RecoveryRequired"
        assert (
            staged_seal.read_bytes() == b"unknown unsealed stage" and not seal.exists()
        )
        staged_seal.unlink()
        staged_seal.parent.rmdir()
    adopted = run("adopt", *adopt)
    assert adopted["status"] == "Attached" and run("adopt", *adopt) == adopted
    assert original.stat().st_ino == saved["inode"]
    if saved["seal"] is not None:
        assert seal.read_bytes().hex() == saved["seal"]
    assert not staged_seal.exists()
    assert run("adopt", "history", SPACE.hex())["cursor"] == 0
    assert (
        run("adopt", "rebind-status", SPACE.hex())["placement"] == "MatchingDestination"
    )
    original.write_bytes(b"new bytes after adoption")
    assert run("adopt", "save", SPACE.hex(), "--key", "now-active")["save"] == 1
    assert (
        run("adopt", *adopt) == adopted
        and original.read_bytes() == b"new bytes after adoption"
    )
    print(
        "CROSS_BOOT_KEEP_CURRENT_AND_ADOPTION_COMPLETED",
        saved["boot"],
        boot,
        recovered,
        flush=True,
    )


if __name__ == "__main__":
    fixture = Path(sys.argv[1])
    if len(sys.argv) == 3 and not sys.argv[2].startswith("--"):
        _interrupt(fixture, sys.argv[2])
    else:
        mode = {
            "--staged-adoption": "sealed",
            "--claimed-adoption": "claim",
        }.get(sys.argv[2] if len(sys.argv) == 3 else "", "published")
        probe(
            fixture,
            adoption_cut=mode,
            prepared_only=sys.argv[2:] == ["--prepared-restore"],
            resume_applying=sys.argv[2:] == ["--resume-applying"],
            applying_pre=sys.argv[2:] == ["--applying-pre"],
            restore_safety=sys.argv[2:]
            in (["--restore-safety"], ["--interrupt-safety"], ["--replan-safety"]),
            interrupt_safety=sys.argv[2:]
            in (["--interrupt-safety"], ["--replan-safety"]),
            replan_safety=sys.argv[2:] == ["--replan-safety"],
        )
