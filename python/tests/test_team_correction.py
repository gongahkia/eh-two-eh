"""Correct a previously accepted revision through the public CLI."""

import json
from contextlib import ExitStack

from test_contextual_cli import invoke, project, result
from test_team_conflict_pilot import Peer, accept, clone, identity, share
from yeokcham.identities import RecordId
from yeokcham.reference_incremental_io import open_incremental


def test_correct_accepted_change_after_teammate_builds_on_it(tmp_path):
    with ExitStack() as signers:
        publisher = identity(tmp_path / "p", signers)
        teammate = identity(tmp_path / "t", signers)
        reviewer_keys = identity(tmp_path / "r", signers)
        work, _, state = project(tmp_path)
        reviewer = Peer(work, state, *reviewer_keys)
        (work / "story").write_text(
            "Original opening.\nShared middle.\nOriginal ending.\n"
        )
        (work / "delivery").write_text("Schedule: Monday.\n")
        reviewer.command("init")
        reviewer.command(
            "team",
            "init",
            "--publisher",
            publisher[0],
            "--publisher",
            teammate[0],
            "--reviewer",
            reviewer.key,
            "--signer-socket",
            reviewer.socket,
        )
        baseline = share(
            Peer(work, state, *publisher), 0, tmp_path / "baseline", "story", "delivery"
        )
        before = accept(reviewer, tmp_path / "before.intent", baseline)
        before_offer = tmp_path / "before"
        before_trust = reviewer.command("invite", before_offer, *reviewer.sign)[
            "clone_trust"
        ]
        author = clone(tmp_path, "author", before_offer, before_trust, *publisher)
        (author.work / "story").write_text(
            "Mistaken opening.\nShared middle.\nOriginal ending.\n"
        )
        (author.work / "delivery").write_text("Schedule: Tuesday.\n")
        (author.work / "temporary").write_text("Accidentally shared.\n")
        mistake_offer = tmp_path / "mistake"
        mistake = share(
            author,
            author.command("save")["save"],
            mistake_offer,
            "story",
            "delivery",
            "temporary",
        )
        reviewer.command("receive", mistake_offer, "--record", mistake)
        original_patch = reviewer.command("preview", mistake, "--published")
        mistaken = accept(reviewer, tmp_path / "mistake.intent", mistake)
        (author.work / "story").write_text("Unsaved private rewrite.\n")
        (author.work / "scratch").write_text("Unsaved private notes.\n")
        (work / "scratch").write_text("Unsaved reviewer notes.\n")
        mistaken_offer = tmp_path / "mistaken"
        mistaken_trust = reviewer.command("invite", mistaken_offer, *reviewer.sign)[
            "clone_trust"
        ]
        colleague = clone(tmp_path, "peer", mistaken_offer, mistaken_trust, *teammate)
        (colleague.work / "story").write_text(
            "Mistaken opening.\nShared middle.\nTeammate ending.\n"
        )
        (colleague.work / "delivery").write_text(
            "Schedule: Tuesday afternoon.\nAsk the warehouse to confirm.\n"
        )
        (colleague.work / "handoff").write_text("New teammate handoff.\n")
        followup_offer = tmp_path / "followup"
        followup = share(
            colleague,
            colleague.command("save")["save"],
            followup_offer,
            "story",
            "delivery",
            "handoff",
        )
        reviewer.command("receive", followup_offer, "--record", followup)
        latest = accept(reviewer, tmp_path / "followup.intent", followup)

        current_offer = tmp_path / "current"
        current_trust = reviewer.command("invite", current_offer, *reviewer.sign)[
            "clone_trust"
        ]
        author.command("receive", current_offer, "--trust", current_trust)
        author.command("catch-up", "--record", latest["record"], *reviewer.sign)

        def revision_checkout(name, receipt):
            checkout = author.command(
                "checkout", receipt["record"], author.work.with_name(name)
            )
            assert checkout["record"] == receipt["record"]
            assert checkout["state"] == receipt["state"] and checkout["save"] == 0
            return checkout["reference"]

        destination = author.work.with_name("current")
        refused = author.refuse("checkout", mistake, destination)
        assert json.loads(refused.stderr)["code"] == "Unavailable"
        assert not destination.exists()

        target = revision_checkout("current", latest)
        base = revision_checkout("after-change", mistaken)
        source = revision_checkout("before-change", before)
        replay = invoke(
            author.work,
            author.state,
            "checkout",
            before["record"],
            author.work.with_name("before-change"),
        ).stdout
        assert b"Accepted record" in replay and source.encode() in replay
        assert author.command("status")["accepted"]["record"] == latest["record"]
        carry = (
            "carry",
            source,
            "story",
            "delivery",
            "temporary",
            "--base",
            base,
            "--onto",
            target,
        )
        correction = author.work.with_name("correction")
        refused = invoke(
            author.work.parent,
            author.state,
            *carry,
            "--to",
            correction,
            "--confirm",
            latest["state"],
            "--json",
            code=1,
        )
        envelope = json.loads(refused.stdout)
        assert envelope["outcome"] == "choice_required"
        assert envelope["result"]["conflicts"] == ["delivery"]
        assert not correction.exists()

        resolved = (*carry, "--keep-current", "delivery")
        preview = result(author.work.parent, author.state, *resolved)
        assert [change["path"] for change in preview["comparison"]["changes"]] == [
            "story",
            "temporary",
        ]
        result(
            author.work.parent,
            author.state,
            *resolved,
            "--to",
            correction,
            "--confirm",
            preview["state"],
        )
        assert (correction / "story").read_text() == (
            "Original opening.\nShared middle.\nTeammate ending.\n"
        )
        assert not (correction / "temporary").exists()
        (correction / "delivery").write_text(
            "Schedule: Monday afternoon.\nAsk the warehouse to confirm.\n"
        )
        corrector = Peer(correction, author.state, *publisher)
        correction_offer = tmp_path / "corrected"
        saved = corrector.command("save")
        mistyped = saved["reference"].rsplit(":", 1)[0] + ":" + latest["state"]
        refused = corrector.refuse(
            "share",
            mistyped,
            "story",
            "--author",
            corrector.key,
            "--prepare",
            "--key",
            "correct-mistake",
        )
        assert json.loads(refused.stderr)["code"] == "IntegrityFailure"
        publication = corrector.command(
            "share",
            saved["reference"],
            "story",
            "delivery",
            "--delete",
            "temporary",
            *corrector.sign,
            "--key",
            "correct-mistake",
            "--offer",
            correction_offer,
        )
        assert publication["basis"] == latest["record"]
        revision = publication["record"]
        reviewer.command("receive", correction_offer, "--record", revision)
        review = reviewer.command("preview", revision)
        assert review["parent"] == latest["record"]
        assert review["review_status"] == "ReviewRequired"
        assert [change["path"] for change in review["changes"]] == [
            "delivery",
            "story",
            "temporary",
        ]
        corrected = accept(reviewer, tmp_path / "correction.intent", revision)

        final_offer = tmp_path / "final"
        final_trust = reviewer.command("invite", final_offer, *reviewer.sign)[
            "clone_trust"
        ]
        verified = clone(tmp_path, "verified", final_offer, final_trust, *reviewer_keys)
        assert verified.command("status")["accepted"]["record"] == corrected["record"]
        assert verified.command("preview", mistake, "--published") == original_patch
        for path in ("story", "delivery", "handoff"):
            assert (verified.work / path).read_bytes() == (
                correction / path
            ).read_bytes()
        assert (verified.work / "handoff").read_text() == "New teammate handoff.\n"
        assert not (verified.work / "temporary").exists()
        assert (author.work / "story").read_text() == "Unsaved private rewrite.\n"
        assert (author.work / "scratch").read_text() == "Unsaved private notes.\n"
        assert (work / "scratch").read_text() == "Unsaved reviewer notes.\n"
        assert not (verified.work / "scratch").exists()
        with (
            open_incremental(str(mistaken_offer)) as (original, _),
            open_incremental(str(final_offer)) as (final, _),
        ):
            assert original.governance is not None and final.governance is not None
            receipts = dict(original.governance.receipts)
            assert RecordId.from_hex(mistaken["record"]) in receipts
            assert receipts.items() <= dict(final.governance.receipts).items()
        signed = mistaken["record"]
        assert (mistaken_offer / "controls" / signed).read_bytes() == (
            final_offer / "controls" / signed
        ).read_bytes()
