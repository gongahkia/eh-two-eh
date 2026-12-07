"""Recover exact private Saves on a replacement device after a real restore."""

import json
import os
import signal
import subprocess
import sys
from contextlib import ExitStack

from test_cli_backup import create_options, recovery_options
from test_contextual_cli import invoke, project, result
from test_team_conflict_pilot import Peer, accept, approve, identity, share
from yeokcham.governed_workflow_store import GovernedWorkflowReader
from yeokcham.save_reference import SaveReference


def test_reviewer_recovers_archive_before_a_teammates_acceptance(tmp_path):
    work, _, state = project(tmp_path)
    (work / "gate").write_text("Use gate A.\n")
    (work / "memo").write_text("Pack the manifest.\n")
    (work / "private").write_text("Private shift note.\n")
    original = result(work, state, "init")
    archive, key = tmp_path / "archive", tmp_path / "offline"
    checkpoint, newer = tmp_path / "checkpoint", tmp_path / "newer"
    pending_offer, accepted_offer = tmp_path / "pending", tmp_path / "accepted"

    with ExitStack() as signers:
        publisher = Peer(work, state, *identity(tmp_path / "publisher", signers))
        reviewer = Peer(work, state, *identity(tmp_path / "reviewer", signers))
        reviewer.command(
            "team",
            "init",
            "--publisher",
            publisher.key,
            "--reviewer",
            reviewer.key,
            "--signer-socket",
            reviewer.socket,
        )
        pending = share(publisher, 0, pending_offer, "memo")
        revision = share(publisher, 0, accepted_offer, "gate")
        approve(reviewer, pending)
        approve(reviewer, revision)
        saved_invitation = reviewer.command("invite", checkpoint, *reviewer.sign)
        receipt = reviewer.command(
            "backup",
            "create",
            archive,
            *create_options(key, reviewer.socket, reviewer.key),
        )
        options = recovery_options(receipt, key)
        fresh = tmp_path / "replacement-state"
        inventory = result(tmp_path, fresh, "backup", "inventory", archive, *options)
        assert set(inventory["pending_review"]) == {pending, revision}
        assert receipt["shared_record"] == inventory["shared_record"]

        intent = tmp_path / "intent"
        reviewer.command(
            "preview", revision, "--author", reviewer.key, "--write-intent", intent
        )
        accepted = reviewer.command(
            "accept", intent, "--key", "accept-gate", "--signer-socket", reviewer.socket
        )
        latest = reviewer.command("invite", newer, *reviewer.sign)
        restored = result(
            tmp_path,
            fresh,
            "backup",
            "recover",
            archive,
            *options,
            "--peer-checkpoint",
            checkpoint,
            "--trust",
            saved_invitation["clone_trust"],
        )
        assert restored["shared_record"] == receipt["shared_record"]
        result(
            work.parent, fresh, "attach", "replacement", "--from", original["reference"]
        )
        replacement = Peer(
            work.with_name("replacement"), fresh, reviewer.key, reviewer.socket
        )
        assert replacement.command("inbox")["proposals"] == []
        replacement.command("receive", pending_offer, "--record", pending)
        assert (
            replacement.command("preview", pending)["review_status"] == "ReviewRequired"
        )
        replacement.command("receive", newer, "--trust", latest["clone_trust"])
        already = replacement.command("preview", revision)
        assert already["status"] == "AlreadyAccepted"
        assert already["accepted_in"] == {revision: [accepted["record"]]}
        replacement.command(
            "catch-up", "--record", accepted["record"], *replacement.sign
        )
        fresh_intent = tmp_path / "replayed-intent"
        replacement.refuse(
            "preview",
            revision,
            "--author",
            reviewer.key,
            "--write-intent",
            fresh_intent,
        )
        assert not fresh_intent.exists()
        assert (replacement.work / "private").read_text() == "Private shift note.\n"


def seed_archive(directory):
    """Seed two private Spaces and one accepted record with disposable signers."""
    work, _, state = project(directory)
    story = work / "story"
    story.write_bytes(b"Dispatch through Gate A.\n")
    original = result(work, state, "init")
    story.write_bytes(b"Dispatch through Gate B.\n")
    milestone = result(work, state, "save", "--key", "gate-b")
    second = work.with_name("dispatch-alternative")
    result(work, state, "attach", str(second), "--from", milestone["reference"])
    (second / "story").write_bytes(b"Use Gate C for the night shift.\n")
    alternative = result(second, state, "save", "--key", "gate-c")
    (work / "unrecorded").write_bytes(b"Remove on restore.\n")
    plan = result(work, state, "restore", "0", "--key", "rewind")
    restored = result(
        work, state, "restore", "--key", "rewind", "--confirm", plan["confirm"]
    )
    assert (
        restored["status"] == "Done"
        and story.read_bytes() == b"Dispatch through Gate A.\n"
    )
    story.write_bytes(b"Dispatch through Gate D this morning.\n")
    result(work, state, "save", "--key", "gate-d")
    plan = result(work, state, "restore", "0", "--key", "rewind-again")
    result(
        work, state, "restore", "--key", "rewind-again", "--confirm", plan["confirm"]
    )
    (work / "working-only").write_bytes(b"Current unrecorded shift note.\n")

    archive, offline = directory / "archive", directory / "offline"
    offline.mkdir(mode=0o700)
    key_file = offline / "recovery"
    checkpoint = directory / "checkpoint"
    with ExitStack() as signers:
        publisher = identity(directory / "publisher", signers)
        reviewer = Peer(work, state, *identity(directory / "reviewer", signers))
        reviewer.command(
            "team",
            "init",
            "--publisher",
            publisher[0],
            "--reviewer",
            reviewer.key,
            "--signer-socket",
            reviewer.socket,
        )
        revision = share(
            Peer(work, state, *publisher), 1, directory / "reviewed", "story"
        )
        accepted = accept(reviewer, directory / "acceptance", revision)
        invitation = reviewer.command("invite", checkpoint, *reviewer.sign)
        created = reviewer.command(
            "backup",
            "create",
            archive,
            *create_options(key_file, reviewer.socket, reviewer.key),
        )
    return (
        work,
        state,
        second,
        original,
        milestone,
        alternative,
        created,
        key_file,
        checkpoint,
        invitation,
        accepted,
    )


def test_inventory_and_exact_recovery_of_a_governed_archive_after_restore(tmp_path):
    (
        source,
        state,
        second,
        original,
        milestone,
        alternative,
        created,
        key_file,
        checkpoint,
        invitation,
        accepted,
    ) = seed_archive(tmp_path)
    assert result(source, state, "status")["cursor"]["save"] == 0
    archive = tmp_path / "archive"
    fresh = tmp_path / "replacement-state"
    options = recovery_options(created, key_file)
    command = ("backup", "inventory", archive, *options)
    missing_input = invoke(
        tmp_path,
        fresh,
        "backup",
        "inventory",
        archive,
        *recovery_options(created, key_file.with_name("missing")),
        "--json",
        code=1,
    )
    missing = json.loads(missing_input.stderr)
    assert missing["code"] == "Unavailable" and "original file" in missing["error"]
    wrong_pin = invoke(tmp_path, fresh, *command[:-1], "f" * 64, "--json", code=1)
    assert json.loads(wrong_pin.stderr)["code"] == "IntegrityFailure"
    wrong_signer = invoke(
        tmp_path,
        fresh,
        "backup",
        "inventory",
        archive,
        "--manifest",
        created["manifest"],
        "--receipt-key",
        "0" * 64,
        "--recovery-key",
        key_file,
        "--json",
        code=1,
    )
    assert json.loads(wrong_signer.stderr)["code"] == "IntegrityFailure"

    inventory = result(tmp_path, fresh, *command)
    assert not fresh.exists()
    assert inventory["space_count"] == 2 and inventory["object_data_verified"] is False
    assert inventory["shared_record"] == accepted["record"]
    assert inventory["whole_history_limit"] is None
    by_reference = {row["reference"]: row for row in inventory["saves"]}
    assert by_reference[original["reference"]]["archived_current"]
    assert by_reference[alternative["reference"]]["archived_current"]
    assert not by_reference[milestone["reference"]]["archived_current"]
    milestone_space = SaveReference.parse(
        milestone["reference"]
    ).capture.workspace.hex()
    alternative_space = SaveReference.parse(
        alternative["reference"]
    ).capture.workspace.hex()
    assert {row["space"] for row in inventory["saves"]} == {
        milestone_space,
        alternative_space,
    }
    assert inventory["save_count"] == len(inventory["saves"]) == created["saves"]
    page = result(tmp_path, fresh, *command, "--limit", "1")
    remaining = result(tmp_path, fresh, *command, "--after", page["next_after"])
    assert page["saves"] + remaining["saves"] == inventory["saves"]
    false_reference = (
        milestone["reference"].rsplit(":", 1)[0] + ":" + alternative["state"]
    )
    wrong_cursor = invoke(
        tmp_path, fresh, *command, "--after", false_reference, "--json", code=1
    )
    assert json.loads(wrong_cursor.stderr)["code"] == "IntegrityFailure"
    filtered = result(tmp_path, fresh, *command, "--space", milestone_space)
    assert all(row["space"] == milestone_space for row in filtered["saves"])
    assert (
        filtered["matched_save_count"]
        == len(filtered["saves"])
        < filtered["save_count"]
    )
    human = invoke(tmp_path, fresh, *command).stdout
    assert b"Whole-history recovery needs the matching --peer-checkpoint" in human
    assert b"Recovery reads and verifies the archived file contents." in human
    assert by_reference[milestone["reference"]]["reference"].encode() in human
    assert not fresh.exists()

    recover = ("backup", "recover", archive, *options)
    recovery_parent = tmp_path / "quick-checkouts"
    recovery_parent.mkdir(mode=0o700)
    current = recovery_parent / "project"
    quick_state = tmp_path / "quick-state"
    choose = (*recover, "--current", current)
    ambiguous = invoke(tmp_path, quick_state, *choose, "--json", code=1)
    assert b"--space" in ambiguous.stderr and not quick_state.exists()
    wrong_space = invoke(
        tmp_path, quick_state, *choose, "--space", "ff" * 16, "--json", code=1
    )
    assert b"no current Save" in wrong_space.stderr and not quick_state.exists()
    chosen = (*choose, "--space", milestone_space)
    interrupted = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import os, signal, sys
from yeokcham.cli import main
from yeokcham.detached_store import DetachedStore

original = DetachedStore._event
def cut(self, event):
    original(self, event)
    if event == "completion-committed":
        os.kill(os.getpid(), signal.SIGKILL)

DetachedStore._event = cut
raise SystemExit(main(sys.argv[1:]))
""",
            *chosen,
        ],
        cwd=tmp_path,
        env={**os.environ, "XDG_STATE_HOME": str(quick_state)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert interrupted.returncode == -signal.SIGKILL and not current.exists()
    quick = result(tmp_path, quick_state, *chosen)
    assert quick["status"] == "Recovered checkout"
    assert quick["archive_reference"] == original["reference"]
    assert (current / "story").read_bytes() == b"Dispatch through Gate A.\n"
    assert not (current / "working-only").exists()
    assert not quick["replayed"]
    assert result(tmp_path, quick_state, *chosen) == {**quick, "replayed": True}
    assert result(current, quick_state, "history")["saves"] == [
        {"save": 0, "parent": None, "state": original["state"]}
    ]
    other = recovery_parent / "keep"
    other.mkdir()
    (other / "note").write_bytes(b"Existing project.\n")
    blocked = invoke(
        tmp_path,
        quick_state,
        *recover,
        "--current",
        other,
        "--space",
        milestone_space,
        "--json",
        code=1,
    )
    assert json.loads(blocked.stderr)["code"] == "DestinationExists"
    assert (other / "note").read_bytes() == b"Existing project.\n"

    incomplete = invoke(
        tmp_path, fresh, *recover, "--peer-checkpoint", checkpoint, "--json", code=1
    )
    err = json.loads(incomplete.stderr)["error"]
    assert all(flag in err for flag in ("--root", "--epoch", "--record", "--policy"))
    absent_checkpoint = invoke(tmp_path, fresh, *recover, "--json", code=1)
    assert (
        "independently pinned peer checkpoint"
        in json.loads(absent_checkpoint.stderr)["error"]
    )
    trust = tmp_path / "checkpoint.trust"
    trust.write_text(invitation["clone_trust"] + "\n")
    full = (
        *recover,
        "--peer-checkpoint",
        checkpoint,
        "--trust-file",
        trust,
    )
    cut = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import os, signal, sys
from yeokcham import archive_install, cli

install = archive_install.install_portable_history

def interrupt(*args):
    install(*args)
    os.kill(os.getpid(), signal.SIGKILL)

archive_install.install_portable_history = interrupt
raise SystemExit(cli.main(sys.argv[1:]))
""",
            *full,
            "--progress",
        ],
        cwd=tmp_path,
        env={**os.environ, "XDG_STATE_HOME": str(fresh)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert cut.returncode == -signal.SIGKILL, cut.stderr
    assert b"archive objects (" in cut.stderr
    staged = list(fresh.rglob("FORMAT"))
    assert len(staged) == 1 and staged[0].parent.name == "history"
    # The archive's verified closure does not authorize changed local bytes.
    objects = staged[0].parent / "objects"
    frame = next(file for file in objects.iterdir() if len(file.name) == 64)
    intact = frame.read_bytes()
    frame.chmod(0o600)
    frame.write_bytes(intact[:-1] + bytes((intact[-1] ^ 1,)))
    frame.chmod(0o400)
    damaged = invoke(tmp_path, fresh, *full, "--json", code=1)
    assert json.loads(damaged.stderr)["code"] == "IntegrityFailure"
    assert not (staged[0].parent.parent.parent / "store").exists()
    frame.chmod(0o600)
    frame.write_bytes(intact)
    frame.chmod(0o400)
    recovered = result(tmp_path, fresh, *full)
    assert recovered["status"] == "Recovered history"
    assert recovered["saves"] == list(by_reference)
    assert set(recovered["current"]) == {
        original["reference"],
        alternative["reference"],
    }
    assert result(tmp_path, fresh, *full) == recovered

    repo = SaveReference.parse(original["reference"]).repository
    old_store = state / "yeokcham-v2/repositories" / repo.hex() / "store"
    recovered_store = fresh / "yeokcham-v2/repositories" / repo.hex() / "store"
    with (
        GovernedWorkflowReader.open(old_store, repo) as before,
        GovernedWorkflowReader.open(recovered_store, repo) as after,
    ):
        for saved in original, alternative:
            space = SaveReference.parse(saved["reference"]).capture.workspace
            assert after.workspace(space) == before.workspace(space)
            assert after.history(space) == before.history(space)
            assert after.inspect_claim(space) is None
        with after._metadata._connection() as db:
            assert db.execute("SELECT count(*) FROM restore_operation").fetchone() == (
                0,
            )
            assert db.execute("SELECT count(*) FROM attachment_active").fetchone() == (
                0,
            )

    # The same spelling as the old path works, with a new native binding.
    replacement = tmp_path / "replacement-projects" / source.name
    replacement.parent.mkdir(mode=0o700)
    continued = result(
        tmp_path,
        fresh,
        "attach",
        replacement,
        "--from",
        original["reference"],
    )
    assert continued["state"] == original["state"]
    assert (replacement / "story").read_bytes() == b"Dispatch through Gate A.\n"
    (replacement / "story").write_bytes(b"Continue at Gate A on the new machine.\n")
    assert result(replacement, fresh, "save")["save"] == 1
    selective = tmp_path / "selective-state"

    for saved, expected in (
        (milestone, b"Dispatch through Gate B.\n"),
        (alternative, b"Use Gate C for the night shift.\n"),
    ):
        recovered = result(tmp_path, selective, *recover, "--save", saved["reference"])
        space = SaveReference.parse(saved["reference"]).capture.workspace.hex()
        destination = source.with_name(f"recovered-{space}")
        continued = result(
            tmp_path, selective, "attach", destination, "--from", recovered["reference"]
        )
        assert continued["state"] == saved["state"]
        assert (destination / "story").read_bytes() == expected
        assert not (destination / "working-only").exists()
    assert (source / "story").read_bytes() == b"Dispatch through Gate A.\n"
    assert (source / "working-only").read_bytes() == b"Current unrecorded shift note.\n"
    assert (second / "story").read_bytes() == b"Use Gate C for the night shift.\n"
