"""Exercise workspace discovery and the everyday CLI with closed stdin."""

import json
import os
import shutil
import stat
import subprocess
import sys
from contextlib import contextmanager

import pytest
from yeokcham import cli, cli_context, codec, content, local_inspection
from yeokcham.attachment_reader import _AttachmentMetadata
from yeokcham.cli import main


def invoke(path, state, *arguments, code=0):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "yeokcham", *arguments],
        cwd=path,
        env={
            **os.environ,
            "XDG_STATE_HOME": str(state),
            "COLUMNS": "80",
            "NO_COLOR": "1",
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == code, (result.stdout, result.stderr)
    return result


def result(path, state, *arguments):
    output = invoke(path, state, *arguments, "--json")
    envelope = json.loads(output.stdout)
    assert envelope["version"] == 1 and envelope["outcome"] == "ok"
    return envelope["result"]


def project(tmp_path):
    parent = tmp_path / "projects"
    parent.mkdir(mode=0o700)
    work = parent / "work"
    work.mkdir()
    nested = work / "nested"
    nested.mkdir()
    (work / "story").write_text("first\n")
    return work, nested, tmp_path / "xdg"


def test_save_and_diff_reuse_chunk_checks_without_skipping_object_reads(
    tmp_path, monkeypatch, capsys
):
    work, _, state = project(tmp_path)
    (work / "asset").write_bytes(b"exact binary\0" * 12000)
    result(work, state, "init")
    (work / "story").write_text("second\n")
    monkeypatch.chdir(work)
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    original_chunks = content.chunk_bytes
    walks = []

    def tracked(feeds):
        walks.append(True)
        yield from original_chunks(feeds)

    monkeypatch.setattr(content, "chunk_bytes", tracked)
    assert main(["save", "--key", "one-scan", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["result"]["save"] == 1
    assert len(walks) == 1

    walks.clear()
    assert main(["diff", "0", "1", "--json"]) == 0
    comparison = json.loads(capsys.readouterr().out)["result"]
    assert [row["path"] for row in comparison["changes"]] == ["story"]
    assert len(walks) == 1

    repository = next((state / "yeokcham-v2" / "repositories").iterdir())
    file, frame = next(
        (file, raw)
        for file in (repository / "store" / "objects").iterdir()
        if file.is_file() and codec.unpack(raw := file.read_bytes()).kind == 13
    )
    original_mode = stat.S_IMODE(file.stat().st_mode)
    file.unlink()
    assert main(["diff", "0", "1", "--json"]) == 1
    assert json.loads(capsys.readouterr().err)["code"] == "Unavailable"
    file.write_bytes(frame[:-1] + bytes([frame[-1] ^ 1]))
    file.chmod(original_mode)
    assert main(["diff", "0", "1", "--json"]) == 1
    assert json.loads(capsys.readouterr().err)["code"] == "IntegrityFailure"
    (work / "story").write_text("also private\n")
    assert main(["save", "--key", "blocked", "--json"]) == 1
    assert json.loads(capsys.readouterr().err)["code"] == "IntegrityFailure"
    assert main(["status", "--recorded", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["result"]["cursor"]["save"] == 1


def test_foreground_service_admits_only_owned_recovery_placement(
    tmp_path, monkeypatch, capsys
):
    work, _, state = project(tmp_path)
    result(work, state, "init")
    monkeypatch.chdir(work)
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    placement = cli_context.native.Placement
    launched = []

    def run(args):
        launched.append(args.context_root)
        return 0

    monkeypatch.setattr(cli, "_service", run)
    monkeypatch.setattr(
        cli_context.native, "inspect", lambda *_: placement.RECOVERY_REQUIRED
    )
    assert main(["service-run", "--once"]) == 0
    assert launched == [work]

    monkeypatch.setattr(
        cli_context.native, "inspect", lambda *_: placement.FOREIGN_OR_SUBSTITUTED
    )
    assert main(["service-run", "--once", "--json"]) == 1
    assert json.loads(capsys.readouterr().err)["code"] == "RecoveryRequired"
    assert launched == [work]


def test_doctor_checks_paths_without_initializing_a_store(tmp_path):
    work, _, state = project(tmp_path)
    assert b"doctor" in invoke(work, state, "--help").stdout
    help_text = b" ".join(invoke(work, state, "restore", "--help").stdout.split())
    assert (
        b"Working files change only when you run the printed confirmation" in help_text
    )
    checked = result(tmp_path, state, "doctor", str(work))
    assert checked == {
        "status": "RuntimeReady",
        "path": str(work),
        "state_path": str(state / "yeokcham-v2"),
        "warnings": [],
    }
    assert not state.exists() and not (work / ".yeokcham-v2").exists()
    work.parent.chmod(0o755)
    error = invoke(work, state, "doctor", "--json", code=1)
    assert json.loads(error.stderr)["code"] == "InvalidStore"
    assert b"0700" in error.stderr and not state.exists()
    work.parent.chmod(0o700)
    initial = result(work, state, "init")
    assert result(work, state, "doctor") == checked
    assert result(work, state, "history")["saves"][0]["state"] == initial["state"]


def test_find_removed_path_and_label_its_previous_save(tmp_path):
    work, nested, state = project(tmp_path)
    (nested / "schedule").write_bytes(b"Tuesday\n")
    first = result(work, state, "init")
    (nested / "schedule").write_bytes(b"Friday\n")
    friday = result(work, state, "save")
    (nested / "schedule").unlink()
    removed = result(work, state, "save")
    (work / "story").write_bytes(b"unrelated\n")
    result(work, state, "save")
    (work / "private").write_bytes(b"unsaved\n")

    page = result(nested, state, "history", "--path", "nested/schedule", "--limit", "1")
    assert page["searched"] == 2 and page["next_before"] == 2
    assert page["saves"] == [
        {
            "save": 2,
            "parent": 1,
            "change": "removed",
            "reference": removed["reference"],
            "previous_reference": friday["reference"],
        }
    ]
    older = result(work, state, "history", "--path", "nested/schedule", "--before", "2")
    assert [(row["change"], row["reference"]) for row in older["saves"]] == [
        ("changed", friday["reference"]),
        ("added", first["reference"]),
    ]
    assert older["next_before"] is None
    assert [
        row["change"]
        for row in result(work, state, "history", "--path", "nested")["saves"]
    ] == [
        "changed",
        "changed",
        "added",
    ]
    assert result(work, state, "history", "--path", "private")["saves"] == []
    assert (
        b"Before removal:"
        in invoke(work, state, "history", "--path", "nested/schedule").stdout
    )

    label = result(nested, state, "label", "before-removal", friday["reference"])
    assert label == {"name": "before-removal", "reference": friday["reference"]}
    assert result(work, state, "label", "before-removal", "1") == label
    refused = invoke(work, state, "label", "before-removal", "2", "--json", code=1)
    assert json.loads(refused.stderr)["code"] == "RequestMismatch"
    assert result(work, state, "label")["labels"] == [label]
    new = work.with_name("friday")
    result(work, state, "attach", str(new), "--from", label["reference"])
    assert result(new, state, "label", "before-removal") == label
    assert (new / "nested" / "schedule").read_bytes() == b"Friday\n"
    assert not (new / "private").exists()
    assert (work / "private").read_bytes() == b"unsaved\n"


def test_everyday_commands_and_exact_confirmation_from_child(tmp_path):
    work, nested, state = project(tmp_path)
    initial = result(nested, state, "init", "..")
    assert initial["save"] == 0
    assert result(work, state, "init") == initial
    assert result(nested, state, "status")["space"] == initial["space"]
    (work / "story").write_text("second\n")
    saved = result(nested, state, "save", "--key", "second")
    assert saved["save"] == 1
    assert result(nested, state, "save", "--key", "second") == saved
    history = result(nested, state, "history", "--space", initial["space"])
    assert [item["save"] for item in history["saves"]] == [0, 1]
    assert [
        item["path"] for item in result(nested, state, "diff", "0", "1")["changes"]
    ] == ["story"]
    preview = result(nested, state, "restore", "0", "--key", "back")
    assert (work / "story").read_text() == "second\n"
    args = ("restore", "--key", "back", "--confirm", preview["confirm"])
    done = result(nested, state, *args)
    assert done["status"] == "Done"
    assert result(nested, state, *args) == done
    assert (work / "story").read_text() == "first\n"


def test_read_working_edits_without_saving(tmp_path):
    work, nested, state = project(tmp_path)
    (work / ".yeokchamignore").write_text("generated\n")
    initial = result(work, state, "init")
    assert result(nested, state, "status")["working_state"] == "clean"
    (work / "generated").write_text("ignored")
    assert result(nested, state, "diff")["changes"] == []
    (work / "story").write_text("unsaved\n")
    (work / "asset").write_bytes(b"\x00asset")
    live = result(nested, state, "status")
    assert (live["working_check"], live["working_state"]) == ("live", "modified")
    recorded = result(nested, state, "status", "--recorded")
    assert (recorded["working_check"], recorded["working_state"]) == (
        "recorded",
        "unknown",
    )
    assert (
        b"Working files unchecked. Run yeokcham-v2 status for a live check."
        in invoke(nested, state, "status", "--recorded").stdout
    )
    page = result(nested, state, "diff", "--limit", "1")
    assert page["changes"][0]["path"] == "asset"
    assert page["changes"][0]["patch"] is None
    tail = result(
        nested, state, "diff", "--after-path-hex", page["next_after_path_hex"]
    )
    assert tail["from"]["save"] == 0 and tail["to"]["working"]
    assert "+unsaved\n" in tail["changes"][0]["patch"]
    assert len(result(nested, state, "history")["saves"]) == 1
    assert (
        result(nested, state, "save")["state"]
        == page["to"]["state"]
        != initial["state"]
    )


def test_contextual_reads_share_metadata_and_live_status_rechecks_after_scan(
    tmp_path, monkeypatch, capsys
):
    work, nested, state = project(tmp_path)
    initial = result(work, state, "init")
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.chdir(nested)
    inspect_image = _AttachmentMetadata._inspect_image
    images = 0

    def count_image(metadata, **kwargs):
        nonlocal images
        images += 1
        return inspect_image(metadata, **kwargs)

    monkeypatch.setattr(_AttachmentMetadata, "_inspect_image", count_image)

    def read(*arguments, expected_images):
        nonlocal images
        images = 0
        assert main([*arguments, "--json"]) == 0
        assert images == expected_images
        return json.loads(capsys.readouterr().out)["result"]

    recorded = read("status", "--recorded", expected_images=2)
    assert recorded["working_state"] == "unknown"
    assert recorded["cursor"] == {"save": 0, "state": initial["state"]}
    assert (
        read("history", "--limit", "50", expected_images=2)["reference"]
        == (initial["reference"])
    )
    (work / "story").write_bytes(b"unsaved\n")
    live = read("status", expected_images=3)
    assert live["working_state"] == "modified"
    assert read("diff", expected_images=3)["changes"][0]["path"] == "story"

    observe_attached = local_inspection.observe_attached

    @contextmanager
    def save_after_scan(*args, **kwargs):
        with observe_attached(*args, **kwargs) as observed:
            yield observed
        result(work, state, "save", "--key", "during-scan")

    with monkeypatch.context() as changed:
        changed.setattr(local_inspection, "observe_attached", save_after_scan)
        stale = read("status", expected_images=3)
    assert stale["cursor"] == recorded["cursor"]
    assert stale["working_state"] == "unknown"
    assert "changed during inspection" in stale["working_reason"]
    assert read("status", expected_images=3)["working_state"] == "clean"


def test_incomplete_scan_identifies_the_limit_and_keeps_previous_save(tmp_path):
    work, nested, state = project(tmp_path)
    result(work, state, "init")
    with (work / "footage").open("wb") as stream:
        stream.truncate(100 * 1024 * 1024 + 1)
    for command in ("save", "diff"):
        failure = invoke(nested, state, command, "--json", code=1)
        detail = json.loads(failure.stderr)["error"]
        assert "104,857,600 source bytes" in detail and "'footage'" in detail
    status = result(nested, state, "status")
    assert (
        status["working_state"] == "unknown" and "footage" in status["working_reason"]
    )
    assert len(result(work, state, "history")["saves"]) == 1
    (work / ".yeokchamignore").write_text("footage\n")
    assert result(work, state, "save")["save"] == 1


def test_carry_conflicts_and_clean_edits_between_exact_saves(tmp_path):
    work, _, state = project(tmp_path)
    root = work.parent
    (work / "story").write_bytes(b"alpha\nkeep\nlast\n")
    (work / "decision").write_bytes(b"Tuesday\n")
    (work / "delete").write_bytes(b"original\n")
    base = result(work, state, "init")["reference"]
    current = root / "current"
    result(work, state, "attach", str(current), "--from", base)
    (current / "story").write_bytes(b"team alpha\nkeep\nlast\n")
    (current / "decision").write_bytes(b"Friday\n")
    (current / "delete").write_bytes(b"edited meanwhile\n")
    target = result(current, state, "save")["reference"]
    (work / "story").write_bytes(b"alpha\nkeep\nprivate last\n")
    (work / "decision").write_bytes(b"Monday\n")
    (work / "delete").unlink()
    (work / "scratch").write_bytes(b"never carry this\n")
    source = result(work, state, "save")["reference"]
    (work / "scratch").write_bytes(b"unsaved private work\n")
    (current / "story").write_bytes(b"unsaved team work\n")
    command = ("carry", source, "story", "decision", "delete", "--onto", target)
    conflict = invoke(root, state, *command, "--json", code=1)
    assert json.loads(conflict.stdout)["result"]["conflicts"] == ["decision", "delete"]
    destination = root / "carried"
    choices = ("--keep-current", "decision", "--take-private", "delete")
    preview = result(root, state, *command, *choices)
    human = invoke(root, state, *command, *choices).stdout
    assert b"private last" in human and preview["state"].encode() in human
    page = result(root, state, *command, *choices, "--limit", "1")
    cursor = page["comparison"]["next_after_path_hex"]
    tail = result(root, state, *command, *choices, "--after-path-hex", cursor)
    assert [change["path"] for change in tail["comparison"]["changes"]] == ["story"]
    assert tail["state"] == page["state"] == preview["state"]
    assert [change["path"] for change in preview["comparison"]["changes"]] == [
        "delete",
        "story",
    ]
    stale = invoke(
        root,
        state,
        *command,
        *choices,
        "--to",
        str(destination),
        "--confirm",
        "a0" * 32,
        code=1,
    )
    assert b"differs from the preview" in stale.stderr and not destination.exists()
    confirm = (
        *command,
        *choices,
        "--to",
        str(destination),
        "--confirm",
        preview["state"],
    )
    receipt = result(root, state, *confirm)
    assert receipt["save"] == 1 and receipt["base"] == target
    assert result(root, state, *confirm) == receipt
    assert (destination / "story").read_bytes() == b"team alpha\nkeep\nprivate last\n"
    assert (destination / "decision").read_bytes() == b"Friday\n"
    assert (
        not (destination / "delete").exists() and not (destination / "scratch").exists()
    )
    assert (work / "scratch").read_bytes() == b"unsaved private work\n"
    assert (current / "story").read_bytes() == b"unsaved team work\n"
    assert result(destination, state, "status")["working_state"] == "clean"


def test_discovery_refuses_copied_workspace_marker(tmp_path):
    work, nested, state = project(tmp_path)
    result(nested, state, "init", "..")
    foreign = work.with_name("foreign")
    shutil.copytree(work, foreign)
    for command in ("save", "status", "history", "diff"):
        denied = invoke(foreign, state, command, code=1)
        assert b"does not own this directory" in denied.stderr
    work.rename(work.with_name("original"))
    foreign.rename(work)
    denied = invoke(work, state, "save", code=1)
    assert b"ForeignOrSubstituted" in denied.stderr


def test_human_diff_preview_and_versioned_refusals(tmp_path):
    work, nested, state = project(tmp_path)
    (work / "binary").write_bytes(b"\x00old")
    invoke(nested, state, "init", "..")
    (work / "story").write_text("second\n")
    (work / "binary").write_bytes(b"\x00new")
    dirty = invoke(nested, state, "status").stdout.decode()
    assert dirty.startswith("You have unsaved changes since private Save #0.")
    saved = invoke(nested, state, "save", "--key", "second").stdout.decode()
    assert saved.startswith("Saved privately as #1.") and "Reference:" in saved
    unchanged = invoke(nested, state, "save").stdout.decode()
    assert unchanged.startswith("Working files already match private Save #1.")
    status = invoke(nested, state, "status").stdout.decode()
    assert status.startswith("Working files match private Save #1.")
    assert "No shared history yet." in status
    diff = invoke(nested, state, "diff", "0", "1").stdout.decode()
    structured = result(nested, state, "diff", "0", "1")
    binary, text = structured["changes"]
    assert binary["patch"] is None and binary["before"]["content"] in diff
    assert "-first\n+second\n" in diff and "+second\n" in text["patch"]
    (work / "story").write_text("unsaved\n")
    preview = invoke(nested, state, "restore", "0", "--key", "preview").stdout.decode()
    assert "Would replace story with its version from Save #0." in preview
    assert "Working State kept:" in preview
    assert (work / "story").read_text() == "unsaved\n"
    error = invoke(nested, state, "--json", "restore", code=2)
    assert json.loads(error.stderr)["code"] == "InvalidArguments"
    error = invoke(nested, state, "--json", "diff", "0", "99", code=1)
    assert json.loads(error.stderr)["outcome"] == "error"


def test_stale_restore_confirmation_offers_a_fresh_preview(tmp_path):
    work, nested, state = project(tmp_path)
    initial = result(work, state, "init")
    story = work / "story"
    story.write_text("initial draft\n")
    preview = result(nested, state, "restore", "0", "--key", "previous")
    story.write_text("later private draft\n")
    saved = result(nested, state, "save", "--key", "later")
    assert saved["save"] == 1
    original = ("restore", "--key", "previous", "--confirm", preview["confirm"])
    refused = invoke(nested, state, *original, code=1)
    assert b"The workspace changed after this restore preview." in refused.stderr
    assert (
        f"yeokcham-v2 restore 0 --space {initial['space']}".encode() in refused.stderr
    )
    structured = invoke(nested, state, *original, "--json", code=1)
    error = json.loads(structured.stderr)
    assert (error["code"], error["error"]) == ("Stale", "Stale: Space preimage changed")
    assert story.read_text() == "later private draft\n"

    fresh = result(nested, state, "restore", "0", "--space", initial["space"])
    result(
        nested,
        state,
        "restore",
        "--space",
        initial["space"],
        "--key-hex",
        fresh["key_hex"],
        "--confirm",
        fresh["confirm"],
    )
    assert story.read_text() == "first\n"
    assert result(nested, state, "diff", "0", "1")["changes"][0]["patch"][-1] == (
        "+later private draft\n"
    )


def test_scoped_restore_preserves_unsaved_files_and_replays(tmp_path):
    work, nested, state = project(tmp_path)
    binary = nested / "program"
    binary.write_bytes(b"\x00\xfforiginal")
    binary.chmod(0o700)
    link = nested / "link"
    link.symlink_to("program")
    original = result(work, state, "init")
    binary.unlink()
    link.unlink()
    link.write_bytes(b"ordinary file")
    current = result(work, state, "save")
    story = work / "story"
    unrelated = work / "new"
    story.write_bytes(b"unsaved edit")
    unrelated.write_bytes(b"unsaved new file")
    story_stat, unrelated_stat = story.stat(), unrelated.stat()

    preview_args = ("restore", "0", "--path", "nested/program", "--path", "nested/link")
    old = result(nested, state, *preview_args, "--key", "scoped-old")
    assert old["target_state"] == original["state"]
    assert old["paths"] == ["nested/link", "nested/program"]
    assert old["actions"] == [
        {"path": "nested/link", "kind": "exchange"},
        {"path": "nested/program", "kind": "install"},
    ]
    assert old == result(nested, state, *preview_args, "--key", "scoped-old")
    wrong = invoke(
        nested,
        state,
        "restore",
        "0",
        "--path",
        "story",
        "--key",
        "scoped-old",
        "--json",
        code=1,
    )
    assert json.loads(wrong.stderr)["code"] == "RequestMismatch"
    assert not binary.exists() and not link.is_symlink()

    link.write_bytes(b"later unrecorded edit")
    stale = invoke(
        nested,
        state,
        "restore",
        "--key",
        "scoped-old",
        "--confirm",
        old["confirm"],
        code=1,
    )
    assert b"--path nested/link --path nested/program" in stale.stderr
    assert not binary.exists() and link.read_bytes() == b"later unrecorded edit"
    assert result(work, state, "history")["cursor"] == current["save"]

    fresh = result(nested, state, *preview_args, "--key", "scoped-new")
    assert fresh["confirm"] != old["confirm"]
    confirmation = ("restore", "--key", "scoped-new", "--confirm", fresh["confirm"])
    done = result(nested, state, *confirmation)
    assert done["status"] == "Done" and done["result_state"] == fresh["result_state"]
    assert binary.read_bytes() == b"\x00\xfforiginal" and binary.stat().st_mode & 0o100
    assert os.readlink(link) == "program"
    assert story.read_bytes() == b"unsaved edit" and story.stat() == story_stat
    assert (
        unrelated.read_bytes() == b"unsaved new file"
        and unrelated.stat() == unrelated_stat
    )
    assert result(work, state, "history")["cursor"] == current["save"]
    changes = result(work, state, "diff")["changes"]
    assert {row["path"] for row in changes} == {
        "new",
        "story",
        "nested/link",
        "nested/program",
    }
    result(work, state, "save")
    assert result(nested, state, *confirmation) == done

    entire = result(work, state, "restore", "0", "--key", "full-after-scoped")
    final = result(
        work,
        state,
        "restore",
        "--key",
        "full-after-scoped",
        "--confirm",
        entire["confirm"],
    )
    assert final["status"] == "Done" and result(work, state, "history")["cursor"] == 0


def test_scoped_restore_rejects_unsafe_selection(tmp_path):
    work, nested, state = project(tmp_path)
    (nested / "old").write_bytes(b"before")
    result(work, state, "init")
    (nested / "old").unlink()
    nested.rmdir()
    nested.symlink_to(work)
    for arguments, message in (
        (("--path", "../story"), b"relative byte path"),
        (("--path", ".yeokcham-v2/attachment.cbor"), b"outside reserved"),
        (("--path", "story", "--path", "story"), b"overlap or repeat"),
        (("--path", "nested/old"), b"existing working directory"),
        (("--path", "nested"), b"file or symlink in the historical Save"),
        (("--path", "gone"), b"file or symlink in the historical Save"),
    ):
        error = invoke(work, state, "restore", "0", *arguments, "--json", code=1)
        assert message in error.stderr
    assert os.readlink(nested) == str(work)
    assert (work / "story").read_bytes() == b"first\n"


def test_exact_handoff_after_sender_dies_with_later_work(tmp_path):
    import select

    work, nested, state = project(tmp_path)
    initial = result(nested, state, "init", "..")
    writer = """
import json, signal, subprocess, sys
from pathlib import Path
Path('story').write_bytes(b'selected\\n')
Path('binary').write_bytes(b'\\x00selected')
receipt = subprocess.check_output([
    sys.executable, '-B', '-m', 'yeokcham', 'save', '--key', 'hand-off', '--json',
], stdin=subprocess.DEVNULL)
Path('story').write_bytes(b'private later version\\n')
Path('scratch').write_bytes(b'unselected work')
print(json.loads(receipt)['result']['reference'], flush=True)
signal.pause()
"""
    with subprocess.Popen(
        [sys.executable, "-B", "-c", writer],
        cwd=work,
        env={**os.environ, "XDG_STATE_HOME": str(state)},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
    ) as process:
        try:
            assert process.stdout is not None
            assert select.select([process.stdout], [], [], 45)[0]
            source = process.stdout.readline().decode().strip()
            assert source.startswith("yc2:")
        finally:
            process.kill()
            process.wait(timeout=10)

    comparison = result(tmp_path, state, "diff", source)
    assert comparison["from"]["state"] == initial["state"]
    assert [change["path"] for change in comparison["changes"]] == ["binary", "story"]
    destination = work.with_name("successor")
    attach = ("attach", str(destination), "--from", source, "--key", "continue")
    progress = invoke(tmp_path, state, *attach, "--progress", "--json")
    assert progress.stderr.splitlines() == [
        b"Verifying the retained Save.",
        b"Preparing and checking the checkout.",
    ]
    continued = json.loads(progress.stdout)["result"]
    assert continued["space"] != initial["space"] and continued["base"] == source
    assert (destination / "story").read_bytes() == b"selected\n"
    assert (destination / "binary").read_bytes() == b"\x00selected"
    assert not (destination / "scratch").exists()
    (destination / "story").write_bytes(b"successor continuation\n")
    saved = result(destination, state, "save", "--key", "continue-work")
    assert saved["base"] == source
    assert result(tmp_path, state, *attach) == continued
    assert (destination / "story").read_bytes() == b"successor continuation\n"
    assert (work / "story").read_bytes() == b"private later version\n"
    assert (work / "scratch").read_bytes() == b"unselected work"

    different = source.rsplit(":", 1)[0] + ":" + "00" * 32
    refused = invoke(tmp_path, state, "diff", different, "--json", code=1)
    assert json.loads(refused.stderr)["code"] == "IntegrityFailure"
    repository, space, _, snapshot = source.removeprefix("yc2:").split(":")
    missing = f"yc2:{repository}:{space}:2:{snapshot}"
    absent = invoke(tmp_path, state, "diff", missing, "--json", code=1)
    assert json.loads(absent.stderr)["code"] == "Unavailable"


def test_init_enrolls_the_workspace_without_creating_a_successor(tmp_path):
    work, _, state = project(tmp_path)
    original = result(work, state, "init")
    binding = result(work, state, "rebind-status")
    assert binding["enrolled"] and binding["generation"] == 0
    assert binding["placement"] == "MatchingDestination"
    assert result(work, state, "init") == original
    assert result(work, state, "rebind-status") == binding


def test_prior_init_can_enroll_its_original_adoption_volume_after_reboot(
    tmp_path, monkeypatch
):
    from yeokcham import _attachment_linux, attachment_adoption, cli_context
    from yeokcham.governed_workflow_store import GovernedWorkflowStore
    from yeokcham.object_files import StoreError

    work, _, state = project(tmp_path)
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    # Recreate a pre-enrollment activation with its original native claim.
    with monkeypatch.context() as old:
        old.setattr(attachment_adoption, "_enroll_adoption", lambda *args: None)
        context, _ = cli_context.initialize(work)
    monkeypatch.setattr(_attachment_linux, "boot_id", lambda: b"b" * 16)
    with GovernedWorkflowStore.open(context.store, context.repository) as store:
        with pytest.raises(StoreError, match="run rebind-enroll"):
            store.plan_rebind(context.space, b"boot")
        marker = work / ".yeokcham-v2/attachment.cbor"
        original = marker.with_name("original")
        marker.rename(original)
        try:
            shutil.copy2(original, marker)
            with pytest.raises(StoreError):
                store.enroll_rebind(context.space)
        finally:
            marker.unlink()
            original.rename(marker)
        with monkeypatch.context() as wrong:
            actual = store._placement
            wrong.setattr(
                store,
                "_placement",
                lambda evidence: (actual(evidence)[0], (b"f" * 16, b"s" * 16)),
            )
            with pytest.raises(StoreError, match="original adoption volume changed"):
                store.enroll_rebind(context.space)
        store.enroll_rebind(context.space)
        plan = store.plan_rebind(context.space, b"boot")
        assert store.confirm_rebind(context.space, b"boot", plan.identity) == plan
    assert cli_context.discover(work) == context
