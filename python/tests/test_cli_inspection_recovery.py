"""CLI discovery, exact history comparison and confirmed restore Recovery."""

import os
from pathlib import Path

import pytest
from test_local_cli import REPO, SPACE, cmd, setup
from test_restore_executor_qualification import attached, stage
from test_restore_symlink_qualification import save_sample
from yeokcham.copy_out_recovery_store import CopyOutRecoveryReader, CopyOutRecoveryStore
from yeokcham.identities import WorkspaceId


def test_cli_space_discovery_exact_diff_and_binary_keys(tmp_path):
    private, work, _ = setup(tmp_path)
    with CopyOutRecoveryStore.open(private, REPO) as store:
        store.register_workspace(WorkspaceId(b"z" * 16))
    page = cmd(private, "space-list", "--limit", "1")
    assert page == {
        "spaces": [{"space": SPACE.hex(), "cursor": None}],
        "next_after": SPACE.hex(),
    }
    assert cmd(private, "space-list", "--after", page["next_after"]) == {
        "spaces": [{"space": (b"z" * 16).hex(), "cursor": None}],
        "next_after": None,
    }
    absent = cmd(private, "status", SPACE.hex())
    assert absent["attachment"]["path"] == str(work)
    assert absent["cursor"] is None and absent["working_state"] == "unknown"

    (work / "exec").write_bytes(b"same contents")
    os.symlink(b"a", os.fsencode(work / "link"))
    (work / "removed").mkdir()
    first = cmd(private, "save", SPACE.hex(), "--key-hex", "0040ff")
    (work / "exec").chmod(0o755)
    (work / "removed").rmdir()
    (work / "link").unlink()
    os.symlink(b"b", os.fsencode(work / "link"))
    raw = Path(os.fsdecode(os.fsencode(work) + b"/name-\xff"))
    raw.write_bytes(b"new")
    second = cmd(private, "save", SPACE.hex(), "--key", "second")
    assert cmd(private, "save", SPACE.hex(), "--key-hex", "0040ff") == first
    params = (
        "diff",
        SPACE.hex(),
        "--from-save",
        str(first["save"]),
        "--to-save",
        str(second["save"]),
    )
    first_page = cmd(private, *params, "--limit", "2")
    assert [row["path"] for row in first_page["changes"]] == ["exec", "link"]
    exe, link = first_page["changes"]
    assert (exe["before"]["mode"], exe["after"]["mode"]) == ("regular", "executable")
    assert exe["before"]["content"] == exe["after"]["content"]
    assert (
        link["after"]["mode"] == "symlink"
        and link["after"]["content"] != link["before"]["content"]
    )
    last = cmd(private, *params, "--after-path-hex", first_page["next_after_path_hex"])
    assert [row["path_hex"] for row in last["changes"]] == [
        b"name-\xff".hex(),
        b"removed".hex(),
    ]
    assert [row["change"] for row in last["changes"]] == ["added", "removed"]
    assert last["next_after_path_hex"] is None

    # Current placement and last durable Save remain distinct.
    work.rename(work.with_name("elsewhere"))
    status = cmd(private, "status", SPACE.hex())
    assert status["cursor"] == {"save": second["save"], "state": second["state"]}
    assert status["working_state"] == "unknown"
    assert status["attachment"]["placement"] == "ChangedLocation"
    assert cmd(private, *params)["changes"] == first_page["changes"] + last["changes"]


@pytest.mark.parametrize("mode", ["keep-current", "restore-safety"])
def test_cli_explicit_recovery_same_key_and_serial(tmp_path, mode):
    with attached(tmp_path, store_type=CopyOutRecoveryStore) as (
        store,
        path,
        work,
        attachment,
    ):
        (work / "file").write_bytes(b"requested target")
        target = save_sample(store, work, tmp_path / "target", b"target")
        (work / "file").write_bytes(b"durable original")
        original = save_sample(store, work, tmp_path / "original", b"original")
        key = b"restore\x00binary"
        restore = stage(store, path, work, attachment, target, key)
        restore.prepare()
        serial = restore.apply_all()
        (work / "file").write_bytes(b"later agent work")
        paused = restore.materialize(serial)
        assert paused.proof is None

        status = cmd(path, "status", SPACE.hex())["restore"]
        assert (
            status["key_hex"] == key.hex()
            and status["serial"] == paused.operation.progress.serial
        )
        args = (
            SPACE.hex(),
            "--key-hex",
            status["key_hex"],
            "--serial",
            str(status["serial"]),
        )
        draft = cmd(path, "restore-recovery-plan", *args, "--mode", mode)
        assert (
            draft["status"] == "Recovery preview"
            and draft["serial"] == status["serial"]
        )
        cmd(
            path,
            "restore-recover",
            *args,
            "--confirm",
            "ff" * 32,
            fail="exact Recovery preview",
        )
        assert (work / "file").read_bytes() == b"later agent work"
        done = cmd(path, "restore-recover", *args, "--confirm", draft["confirm"])
        assert done["status"] == "Done"
        assert (
            cmd(path, "restore-recover", *args, "--confirm", draft["confirm"]) == done
        )
        assert cmd(path, "status", SPACE.hex())["restore"] is None
        with CopyOutRecoveryReader.open(path, REPO) as reader:
            current = reader.workspace(SPACE).cursor
            assert (
                reader.read_snapshot(original.capture, max_file_bytes=100)[
                    (b"file",)
                ].data
                == b"durable original"
            )
            states = [
                reader.read_snapshot(item.identity, max_file_bytes=100)[(b"file",)].data
                for item in reader.history(SPACE)
            ]
            assert b"later agent work" in states
        if mode == "keep-current":
            assert (work / "file").read_bytes() == b"later agent work"
        else:
            assert current == original.capture
            assert (work / "file").read_bytes() == b"durable original"


def test_cli_resume_same_intent_after_obstruction_is_preserved_elsewhere(tmp_path):
    with attached(tmp_path, store_type=CopyOutRecoveryStore) as (
        store,
        path,
        work,
        attachment,
    ):
        (work / "file").write_bytes(b"requested")
        target = save_sample(store, work, tmp_path / "target", b"target")
        (work / "file").write_bytes(b"retained")
        save_sample(store, work, tmp_path / "source", b"source")
        key = b"same intent"
        restore = stage(store, path, work, attachment, target, key)
        restore.prepare()
        applying = restore.apply_all()
        later = work / "later"
        later.write_bytes(b"preserve separately")
        paused = restore.materialize(applying)
        assert paused.proof is None
        serial = paused.operation.progress.serial
        args = ("restore-resume", SPACE.hex(), "--key-hex", key.hex(), "--serial")
        cmd(path, *args, str(applying), fail="explicit restore Recovery plan")
        cmd(path, *args, str(serial), fail="target")
        assert later.read_bytes() == b"preserve separately"
        retained = tmp_path / "retained-later"
        later.rename(retained)
        done = cmd(path, *args, str(serial))
        assert done["status"] == "Done"
        assert cmd(path, *args, str(serial)) == done
        assert retained.read_bytes() == b"preserve separately"
        assert (work / "file").read_bytes() == b"requested"
