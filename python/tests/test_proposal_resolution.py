"""Resolve exact signed proposals without carrying their approvals forward."""

import json
from contextlib import ExitStack
from dataclasses import replace

import pytest
from test_contextual_cli import invoke
from test_team_conflict_pilot import Peer, accept, approve, clone, identity, share
from yeokcham import cli_context
from yeokcham.errors import Code, ContentError
from yeokcham.governed_workflow_store import GovernedWorkflowStore
from yeokcham.identities import RecordId
from yeokcham.reference_acceptance import ComposedIntent
from yeokcham.reference_workflow_cli import _public_key
from yeokcham.ssh_agent_signer import ssh_agent_signer


def test_resolve_review_accept_and_clone_competing_proposals(tmp_path, monkeypatch):
    with ExitStack() as signers:
        root, root_socket = identity(tmp_path / "authority", signers)
        accepting = identity(tmp_path / "accepting", signers)
        first = identity(tmp_path / "first-key", signers)
        second = identity(tmp_path / "second-key", signers)
        reviewer = identity(tmp_path / "reviewer-key", signers)
        work = tmp_path / "checkout" / "project"
        work.parent.mkdir(mode=0o700)
        work.mkdir()
        peer = Peer(work, tmp_path / "state", *accepting)
        peer.command("init")
        peer.command(
            "team",
            "init",
            "--root",
            root,
            "--signer-socket",
            root_socket,
            "--reviewer",
            peer.key,
            "--publisher",
            first[0],
            "--publisher",
            second[0],
            "--publisher",
            reviewer[0],
        )
        (work / "schedule").write_text("Tuesday\n")
        (work / "tree").mkdir()
        (work / "tree" / "item").write_text("original\n")
        baseline_save = peer.command("save")["save"]
        initial = share(
            Peer(work, peer.state, *first),
            baseline_save,
            tmp_path / "initial.offer",
            "schedule",
            "tree",
        )
        baseline = accept(peer, tmp_path / "initial.intent", initial)

        monkeypatch.setenv("XDG_STATE_HOME", str(peer.state))
        context = cli_context.discover(work)
        with GovernedWorkflowStore.open(context.store, context.repository) as store:
            authority = store._trust()
            with store._metadata._connection() as db:
                policy = store._policy(db, authority)
            # a team may leave ordinary proposals unreviewed
            store.sign_review_policy(
                replace(policy, parent=policy.identity, approvals=0),
                ssh_agent_signer(root_socket, _public_key(str(root))),
            )
        invitation = tmp_path / "baseline"
        trust = peer.command("invite", invitation, *peer.sign)["clone_trust"]
        left = clone(tmp_path, "left", invitation, trust, *first)
        right = clone(tmp_path, "right", invitation, trust, *second)
        (left.work / "schedule").write_text("Friday\n")
        (left.work / "tree" / "item").unlink()
        (left.work / "tree").rmdir()
        (left.work / "left").write_text("only from the first revision\n")
        (right.work / "schedule").write_text("Wednesday\n")
        (right.work / "tree" / "item").write_text("updated\n")
        (right.work / "right").write_text("only from the second revision\n")
        left_save = left.command("save")["save"]
        right_save = right.command("save")["save"]
        left_offer = tmp_path / "left.offer"
        right_offer = tmp_path / "right.offer"
        twin_offer = tmp_path / "twin.offer"
        a = share(left, left_save, left_offer, "schedule", "left", "--delete", "tree")
        b = share(right, right_save, right_offer, "schedule", "right", "tree/item")
        twin = share(left, left_save, twin_offer, "schedule")
        for offer, record in ((left_offer, a), (right_offer, b), (twin_offer, twin)):
            peer.command("receive", offer, "--record", record)
        approve(peer, a)
        (work / "private").write_text("local working edit\n")

        records = (a, b, twin)
        first_choice = ("--choose", f"schedule={a}")
        second_choice = ("--choose", f"tree={b}")
        conflict = json.loads(peer.refuse("preview", *records).stdout)["result"]
        assert conflict["status"] == "Conflicted"
        assert conflict["conflicts"] == [
            [b"schedule".hex()],
            [b"tree".hex()],
        ]
        partial = json.loads(peer.refuse("preview", *records, *first_choice).stdout)[
            "result"
        ]
        assert partial["status"] == "Conflicted" and "state" not in partial
        for choice in (f"left={a}", f"tree={twin}"):
            failed = peer.refuse("preview", *records, "--choose", choice)
            assert json.loads(failed.stderr)["code"] == "InvalidContent"

        proposal = tmp_path / "selected.proposal"
        intent_file = tmp_path / "selected.intent"
        draft = peer.command(
            "preview",
            *records,
            *second_choice,
            *first_choice,
            "--author",
            peer.key,
            "--write-proposal",
            proposal,
        )
        assert draft["status"] == "ProposalPrepared"
        assert draft["review_status"] == "ReviewRequired"
        original = ComposedIntent.decode(proposal.read_bytes())
        assert original.parent.record.hex() == baseline["record"]
        assert original.choice_requests() == (
            ((b"schedule",), RecordId.from_hex(a)),
            ((b"tree",), RecordId.from_hex(b)),
        )
        over_budget = replace(
            original, choices=(replace(original.choices[0], path=(b"p" * 200,) * 32),)
        )
        with pytest.raises(ContentError) as error:
            over_budget.signing_bytes()
        assert error.value.code is Code.RESOURCE_LIMIT
        changed = tmp_path / "false-context.proposal"
        changed.write_bytes(
            replace(
                original,
                choices=(
                    replace(original.choices[0], context=RecordId(bytes(32))),
                    original.choices[1],
                ),
            ).signing_bytes()
        )
        assert (
            json.loads(peer.refuse("preview", "--resolution", changed).stderr)["code"]
            == "IntegrityFailure"
        )
        inspection = peer.command("preview", "--resolution", proposal)
        assert inspection["state"] == draft["state"]
        assert {change["path"] for change in inspection["changes"]} == {
            "schedule",
            "tree/item",
            "left",
            "right",
        }
        peer.refuse("preview", "--resolution", proposal, "--write-intent", intent_file)
        assert not intent_file.exists()

        for author in (peer, Peer(work, peer.state, *first)):
            refused = author.refuse(
                "review", "approve", "--resolution", proposal, *author.sign
            )
            assert b"independent reviewer" in refused.stderr
        approved = peer.command(
            "review",
            "approve",
            "--resolution",
            proposal,
            "--author",
            reviewer[0],
            "--signer-socket",
            reviewer[1],
        )
        assert approved["status"] == "Recorded"

        # another source with the same bytes at the conflict path needs fresh review
        alternate = tmp_path / "alternate.proposal"
        again = peer.command(
            "preview",
            *records,
            "--choose",
            f"schedule={twin}",
            *second_choice,
            "--author",
            peer.key,
            "--write-proposal",
            alternate,
        )
        assert again["state"] == draft["state"]
        assert again["review_request"] != draft["review_request"]
        assert again["review_status"] == "ReviewRequired"
        ready = peer.command(
            "preview", "--resolution", proposal, "--write-intent", intent_file
        )
        exact = ComposedIntent.decode(intent_file.read_bytes())
        assert replace(exact, review_context=None) == original
        assert exact.review_context is not None
        assert exact.review_context.hex() == ready["review_context"]
        substituted = tmp_path / "substituted.intent"
        substituted.write_bytes(
            replace(
                ComposedIntent.decode(alternate.read_bytes()),
                review_context=exact.review_context,
            ).signing_bytes()
        )
        assert (
            b"required exact review"
            in peer.refuse(
                "accept",
                substituted,
                "--key",
                "resolution",
                "--signer-socket",
                peer.socket,
            ).stderr
        )
        assert peer.command("status")["accepted"]["record"] == baseline["record"]
        command = (
            "accept",
            intent_file,
            "--key",
            "resolution",
            "--signer-socket",
            peer.socket,
        )
        accepted = peer.command(*command)
        assert peer.command(*command) == accepted
        assert accepted["state"] == draft["state"]
        assert (work / "schedule").read_text() == "Tuesday\n"
        assert (work / "tree" / "item").read_text() == "original\n"
        assert (work / "private").read_text() == "local working edit\n"
        assert not (work / "left").exists() and not (work / "right").exists()
        invoke(work, peer.state, "preview", "--resolution", proposal, code=1)

        offered = tmp_path / "resolved"
        result = peer.command("invite", offered, *peer.sign)
        received = clone(
            tmp_path, "resolved-peer", offered, result["clone_trust"], *reviewer
        )
        assert (received.work / "schedule").read_text() == "Friday\n"
        assert (received.work / "tree" / "item").read_text() == "updated\n"
        assert (received.work / "left").read_text() == "only from the first revision\n"
        assert (
            received.work / "right"
        ).read_text() == "only from the second revision\n"
