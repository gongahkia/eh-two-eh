"""Bring a verified checkout forward using the same native journal as restore."""

import json
import os
import signal
import subprocess
import sys
from contextlib import ExitStack

from test_cli_backup import create_options, recovery_options
from test_contextual_cli import invoke, project, result
from test_team_conflict_pilot import Peer, accept, clone, identity, share


def test_update_carries_private_edits_with_a_confirmed_merge(tmp_path):
    with ExitStack() as signers:
        publisher = identity(tmp_path / "p", signers)
        reviewer_keys = identity(tmp_path / "r", signers)
        work, _, state = project(tmp_path)
        reviewer = Peer(work, state, *reviewer_keys)
        author = Peer(work, state, *publisher)
        (work / "checklist").write_text("First\nKeep sealed packaging\nLast\n")
        (work / "old-map").write_text("The original map\n")
        reviewer.command("init")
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
        original = accept(
            reviewer,
            tmp_path / "first-intent",
            share(author, 0, tmp_path / "baseline", "story", "checklist", "old-map"),
        )
        invite = tmp_path / "first"
        trust = reviewer.command("invite", invite, *reviewer.sign)["clone_trust"]
        peer = clone(tmp_path, "peer", invite, trust, *publisher)
        draft = peer.work / "private-note"
        draft.write_text("Original draft\n")
        before = peer.command("save")
        draft.write_text("Original draft\nUnsaved handoff\n")
        (peer.work / "checklist").write_text(
            "First\nKeep sealed packaging\nLocal last\n"
        )
        (peer.work / "story").write_text("Private wording\n")
        (peer.work / "old-map").write_text("Annotated old map\n")

        (work / "checklist").write_text("Team first\nKeep sealed packaging\nLast\n")
        (work / "story").write_text("Team wording\n")
        (work / "old-map").unlink()
        saved = author.command("save")["save"]
        revision = author.command(
            "share",
            str(saved),
            "story",
            "checklist",
            "--delete",
            "old-map",
            *author.sign,
            "--key",
            "latest",
            "--offer",
            tmp_path / "latest-offer",
        )["record"]
        latest = accept(reviewer, tmp_path / "latest-intent", revision)
        offer = tmp_path / "latest"
        trust = reviewer.command("invite", offer, *reviewer.sign)["clone_trust"]
        peer.command("receive", offer, "--trust", trust)
        record = latest["record"]
        attempt = ("update", record, "--carry")
        refused = invoke(peer.work, peer.state, *attempt, "--json", code=1)
        conflict = json.loads(refused.stdout)
        assert conflict["outcome"] == "choice_required"
        assert conflict["result"]["conflicts"] == ["old-map", "story"]
        assert (peer.work / "old-map").read_text() == "Annotated old map\n"
        assert peer.command("history")["cursor"] == before["save"]

        selected = (*attempt, "--keep-team", "old-map", "--take-private", "story")
        preview = peer.command(*selected)
        assert preview["team_changes"] == ["checklist", "old-map", "story"]
        assert preview["private_changes"] == ["checklist", "private-note", "story"]
        assert preview["target_state"] != latest["state"]
        assert peer.command("status")["checkout_base"] == original["record"]
        confirm = (
            "update",
            "--key-hex",
            preview["key_hex"],
            "--confirm",
            preview["confirm"],
        )
        draft.write_text("Original draft\nUnsaved handoff\nLater edit\n")
        stale = invoke(peer.work, peer.state, *confirm, code=1)
        assert b"--carry" in stale.stderr and draft.read_text().endswith("Later edit\n")
        assert (peer.work / "old-map").is_file()

        preview = peer.command(*selected)
        confirm = (
            "update",
            "--key-hex",
            preview["key_hex"],
            "--confirm",
            preview["confirm"],
        )
        _interrupt_update(peer, confirm)
        applied = peer.command(*confirm)
        assert (
            applied["updated_save"] == 3
            and applied["target_state"] == preview["target_state"]
        )
        assert peer.command(*confirm) == {**applied, "replayed": True}
        status = peer.command("status")
        assert status["checkout_base"] == record and status["working_state"] == "clean"
        assert status["accepted"]["record"] == original["record"]
        assert (
            peer.work / "checklist"
        ).read_text() == "Team first\nKeep sealed packaging\nLocal last\n"
        assert (peer.work / "story").read_text() == "Private wording\n"
        assert not (peer.work / "old-map").exists()
        assert draft.read_text() == "Original draft\nUnsaved handoff\nLater edit\n"
        safety = peer.command("diff", "1", "2")
        assert {change["path"] for change in safety["changes"]} == {
            "checklist",
            "old-map",
            "private-note",
            "story",
        }
        assert peer.command("history")["cursor"] == 3


def test_update_preview_guards_private_work_and_resumes_exact_record(tmp_path):
    with ExitStack() as signers:
        publisher = identity(tmp_path / "p", signers)
        reviewer_keys = identity(tmp_path / "r", signers)
        work, _, state = project(tmp_path)
        reviewer = Peer(work, state, *reviewer_keys)
        author = Peer(work, state, *publisher)
        (work / "outdated").write_text("Earlier stock list.\n")
        reviewer.command("init")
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
        baseline = share(author, 0, tmp_path / "baseline", "story", "outdated")
        first = accept(reviewer, tmp_path / "first-intent", baseline)
        start = tmp_path / "start"
        initial_trust = reviewer.command("invite", start, *reviewer.sign)["clone_trust"]
        worker = clone(tmp_path, "worker", start, initial_trust, *publisher)
        save0 = worker.command("history")["saves"][0]
        story, outdated = worker.work / "story", worker.work / "outdated"

        (work / "story").write_text("The delivery moved to Friday.\n")
        (work / "new-file").write_text("Notify dispatch.\n")
        (work / "outdated").unlink()
        saved = author.command("save")
        offer = tmp_path / "update-offer"
        revision = author.command(
            "share",
            str(saved["save"]),
            "story",
            "new-file",
            "--delete",
            "outdated",
            *author.sign,
            "--key",
            "update-offer",
            "--offer",
            offer,
        )["record"]
        friday = accept(reviewer, tmp_path / "friday-intent", revision)
        record = friday["record"]
        assert (
            json.loads(worker.refuse("update", record).stderr)["code"] == "Unavailable"
        )
        later = tmp_path / "later"
        trust = reviewer.command("invite", later, *reviewer.sign)["clone_trust"]
        worker.command("receive", later, "--trust-file", _trust_file(tmp_path, trust))
        assert (story.read_text(), outdated.read_text()) == (
            "first\n",
            "Earlier stock list.\n",
        )

        outdated.write_text("Private unsaved edit to a file the update would delete.\n")
        story.write_text("Private unsaved edit to a file the update would replace.\n")
        assert (
            json.loads(worker.refuse("update", record).stderr)["code"]
            == "DirtyCheckout"
        )
        assert outdated.read_text().startswith("Private unsaved")
        assert story.read_text().startswith("Private unsaved")
        private = worker.command("save")
        assert (
            json.loads(worker.refuse("update", record).stderr)["code"]
            == "PrivateChanges"
        )
        restore = worker.command("restore", "0")
        worker.command(
            "restore", "--key-hex", restore["key_hex"], "--confirm", restore["confirm"]
        )

        preview = worker.command("update", record)
        assert (
            preview["target_record"] == record
            and preview["target_state"] == friday["state"]
        )
        assert {action["path"]: action["kind"] for action in preview["actions"]} == {
            "new-file": "install",
            "outdated": "retain",
            "story": "exchange",
        }
        assert (story.read_text(), outdated.read_text()) == (
            "first\n",
            "Earlier stock list.\n",
        )
        confirmation = (
            "update",
            "--key-hex",
            preview["key_hex"],
            "--confirm",
            preview["confirm"],
        )
        story.write_text("Unsaved edit after preview.\n")
        stale = invoke(worker.work, worker.state, *confirmation, code=1)
        assert f"yeokcham-v2 update {record}".encode() in stale.stderr
        assert story.read_text() == "Unsaved edit after preview.\n"
        story.write_text("first\n")
        preview = worker.command("update", record)
        confirmation = (
            "update",
            "--key-hex",
            preview["key_hex"],
            "--confirm",
            preview["confirm"],
        )

        # Interrupt the real journal after an atomic move and before its acknowledgement.
        _interrupt_update(worker, confirmation)
        acquired = worker.command("restore-status", "--key-hex", preview["key_hex"])
        assert acquired["status"] == "applying" and acquired["target_record"] == record
        applied = worker.command(*confirmation)
        assert applied["updated_save"] == 2 and applied["target_record"] == record
        assert not applied["replayed"]
        assert worker.command(*confirmation) == {**applied, "replayed": True}
        replay = invoke(worker.work, worker.state, *confirmation)
        assert b"This update was already applied as private Save #2." in replay.stdout
        current = worker.command("status")
        assert (
            current["checkout_base"] == record and current["working_state"] == "clean"
        )
        assert current["accepted"]["record"] == first["record"]
        assert story.read_text() == "The delivery moved to Friday.\n"
        assert not outdated.exists()
        assert (worker.work / "new-file").read_text() == "Notify dispatch.\n"
        assert worker.command("history")["saves"] == [
            save0,
            {"save": 1, "parent": 0, "state": private["state"]},
            {"save": 2, "parent": 0, "state": friday["state"]},
        ]

        historical = worker.command(
            "share",
            private["reference"],
            "story",
            "--author",
            worker.key,
            "--prepare",
            "--key",
            "historical",
        )
        assert (
            worker.command("publish", historical["publication_reference"])["basis"]
            == first["record"]
        )
        story.write_text("Share an edit on the updated accepted base.\n")
        after = worker.command("save")
        new = worker.command(
            "share",
            after["reference"],
            "story",
            "--author",
            worker.key,
            "--prepare",
            "--key",
            "updated",
        )
        assert (
            worker.command("publish", new["publication_reference"])["basis"] == record
        )

        # A post-move edit takes the journal's private recovery path.
        peer = clone(tmp_path, "returning", start, initial_trust, *publisher)
        peer.command("receive", later, "--trust", trust)
        paused = peer.command("update", record)
        retry = (
            "update",
            "--key-hex",
            paused["key_hex"],
            "--confirm",
            paused["confirm"],
        )
        _interrupt_update(peer, retry)
        later_edit = peer.work / "story"
        assert later_edit.read_text() == "first\n"
        later_edit.write_text("Work after the interruption.\n")
        pause = json.loads(peer.refuse(*retry).stdout)["result"]
        assert pause["status"] == "paused"
        options = ("--key-hex", paused["key_hex"], "--serial", str(pause["serial"]))
        draft = peer.command(
            "restore-recovery-plan", *options, "--mode", "keep-current"
        )
        recovered = peer.command(
            "restore-recover", *options, "--confirm", draft["confirm"]
        )
        assert recovered["update_recovered"] and "updated_save" not in recovered
        assert later_edit.read_text() == "Work after the interruption.\n"
        assert peer.command("status")["checkout_base"] == first["record"]
        rewind = peer.command("restore", "0")
        peer.command(
            "restore", "--key-hex", rewind["key_hex"], "--confirm", rewind["confirm"]
        )

        # A later accepted record can reproduce the original team's exact bytes.
        (work / "story").write_text("first\n")
        (work / "outdated").write_text("Earlier stock list.\n")
        (work / "new-file").unlink()
        revision = author.command(
            "share",
            str(author.command("save")["save"]),
            "story",
            "outdated",
            "--delete",
            "new-file",
            *author.sign,
            "--key",
            "back-to-original",
        )["record"]
        restored = accept(reviewer, tmp_path / "reversion-intent", revision)
        assert (
            restored["state"] == first["state"]
            and restored["record"] != first["record"]
        )
        checkpoint = tmp_path / "same-state"
        new_trust = reviewer.command("invite", checkpoint, *reviewer.sign)[
            "clone_trust"
        ]
        peer.command("receive", checkpoint, "--trust", new_trust)
        receipt = tmp_path / "membership.receipt"
        peer.command("team", "acknowledge", receipt, "--trust", new_trust, *peer.sign)
        peer.command("team", "record-receipt", receipt)
        offline = tmp_path / "offline"
        offline.mkdir(mode=0o700)
        full, archive, offline_key = (
            tmp_path / "full",
            tmp_path / "archive",
            offline / "key",
        )
        backup_options = create_options(offline_key, reviewer.socket, reviewer.key)
        base = peer.command("backup", "create", full, *backup_options)
        plan = peer.command("update", restored["record"])
        assert plan["actions"] == []
        basis_only = peer.command(
            "update", "--key-hex", plan["key_hex"], "--confirm", plan["confirm"]
        )
        history = peer.command("history")
        assert history["cursor"] == basis_only["updated_save"] > 0
        assert (
            history["saves"][0]["state"]
            == history["saves"][-1]["state"]
            == first["state"]
        )
        assert peer.command("status")["checkout_base"] == restored["record"]
        assert peer.command("save")["save"] == basis_only["updated_save"]

        # Managed whole-history recovery preserves both exact Save occurrences.
        peer.command("catch-up", "--record", restored["record"], *reviewer.sign)
        created = peer.command(
            "backup",
            "create",
            archive,
            "--key",
            "incremental",
            *backup_options[2:],
            "--base",
            full,
            "--base-manifest",
            base["manifest"],
        )
        fresh = tmp_path / "fresh"
        recovered_history = result(
            tmp_path,
            fresh,
            "backup",
            "recover",
            archive,
            *recovery_options(created, offline_key),
            "--base",
            full,
            "--peer-checkpoint",
            checkpoint,
            "--trust-file",
            _trust_file(tmp_path, new_trust),
        )
        assert recovered_history["current"] == [history["reference"]]
        assert len(recovered_history["saves"]) == len(history["saves"])


def _interrupt_update(peer, confirmation):
    interrupted = subprocess.run(
        [sys.executable, "-B", "-c", _INTERRUPT, *confirmation],
        cwd=peer.work,
        env={**os.environ, "XDG_STATE_HOME": str(peer.state)},
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert interrupted.returncode == -signal.SIGKILL, interrupted.stderr


def _trust_file(tmp_path, trust):
    file = tmp_path / "trust"
    file.write_text(trust + "\n")
    return file


_INTERRUPT = """
import os
import signal
import sys
from yeokcham.cli import main
from yeokcham.detached_store import DetachedStore

event = DetachedStore._event
def interrupt(self, name):
    if name == "restore-action-renamed":
        os.kill(os.getpid(), signal.SIGKILL)
    event(self, name)
DetachedStore._event = interrupt
raise SystemExit(main(sys.argv[1:]))
"""
