"""Exercise two independent installations through the user-facing commands."""

import base64
import json
import subprocess

import pytest
from test_cli_backup import signer
from test_contextual_cli import invoke, project, result
from yeokcham.reference_workflow_cli import _public_key


def test_signing_help_explains_absolute_socket_path(tmp_path):
    for command in ("share", "review", "accept", "invite"):
        help_text = invoke(tmp_path, tmp_path / "state", command, "--help").stdout
        assert b"absolute path to the local SSH agent socket" in b" ".join(
            help_text.split()
        )


def test_share_receive_review_and_accept_from_two_workspaces(tmp_path):
    work, _, state = project(tmp_path)
    (work / "private").write_bytes(b"private from the very first Save")
    initial = result(work, state, "init")
    reviewer_dir = tmp_path / "r"
    reviewer_dir.mkdir()
    with (
        signer(tmp_path) as (socket, _),
        signer(reviewer_dir) as (review_socket, reviewer),
    ):
        author_file = str(tmp_path / "signer.pub")
        reviewer_file = str(reviewer_dir / "signer.pub")
        setup = (
            "team",
            "init",
            "--publisher",
            author_file,
            "--reviewer",
            reviewer_file,
            "--signer-socket",
            str(review_socket),
        )
        for option, value, code in (
            ("--publisher", reviewer_file, "InvalidContent"),
            ("--signer-socket", str(socket), "Unavailable"),
        ):
            invalid = list(setup)
            invalid[invalid.index(option) + 1] = value
            refused = invoke(work, state, *invalid, "--json", code=1)
            assert json.loads(refused.stderr)["code"] == code
        refused = invoke(
            work,
            state,
            "invite",
            str(tmp_path / "missing"),
            "--author",
            reviewer_file,
            "--signer-socket",
            str(review_socket),
            "--json",
            code=1,
        )
        assert "team init" in json.loads(refused.stderr)["error"]
        team = result(work, state, *setup)
        assert team["root"] == reviewer and team["state"] != initial["state"]
        assert result(work, state, *setup) == team
        assert result(work, state, "status")["cursor"]["state"] == initial["state"]
        conflicting = list(setup)
        conflicting[3] = "11" * 32
        failed = invoke(work, state, *conflicting, "--json", code=1)
        assert json.loads(failed.stderr)["code"] == "RequestMismatch"
        sign = ("--author", author_file, "--signer-socket", str(socket))
        review_sign = ("--author", reviewer_file, "--signer-socket", str(review_socket))
        bundle = tmp_path / "bundle"
        offered = result(
            work,
            state,
            "invite",
            str(bundle),
            *review_sign,
        )
        peer, peer_state = work.with_name("peer"), tmp_path / "peer-state"
        result(
            tmp_path,
            peer_state,
            "clone",
            str(bundle),
            str(peer),
            "--trust",
            offered["clone_trust"],
        )
        assert not (peer / "story").exists() and not (peer / "private").exists()
        assert (work / "private").read_bytes() == b"private from the very first Save"
        (work / "story").write_text("for review\n")
        (work / "private").write_text("personal notes")
        (peer / "local").write_text("independent edit")
        result(work, state, "save")
        offer = tmp_path / "revision"
        publish = (
            "share",
            "1",
            "story",
            *sign,
            "--key",
            "publish",
            "--offer",
            str(offer),
        )
        shared = result(work, state, *publish)
        revision = shared["record"]
        assert result(work, state, *publish) == shared
        assert b"personal notes" not in offer.read_bytes()
        result(peer, peer_state, "receive", str(offer), "--record", revision)
        queued = result(peer, peer_state, "inbox")["proposals"][0]
        assert queued["record"] == revision
        assert queued["selected_paths"] == ["story"]
        assert queued["action"] == "InspectProposal"
        assert (
            result(peer, peer_state, "status")["accepted"]["record"] == team["record"]
        )
        assert not (peer / "story").exists()
        preview = result(peer, peer_state, "preview", revision)
        assert [change["path"] for change in preview["changes"]] == ["story"]
        assert preview["review_status"] == "ReviewRequired"
        premature = tmp_path / "premature"
        refused = invoke(
            peer,
            peer_state,
            "preview",
            revision,
            "--author",
            reviewer_file,
            "--write-intent",
            str(premature),
            "--json",
            code=1,
        )
        assert json.loads(refused.stdout)["outcome"] == "choice_required"
        assert not premature.exists()
        assert "+for review\n" in preview["comparison"]["changes"][0]["patch"]
        human = invoke(peer, peer_state, "preview", revision).stdout
        assert human.startswith(b"Review required before acceptance.")
        assert b"+for review" in human
        fingerprint = subprocess.check_output(
            ["ssh-keygen", "-lf", author_file], timeout=5
        ).split()[1]
        assert b"Signing key: " + fingerprint in human
        assert "signing_fingerprints" not in preview
        result(
            peer, peer_state, "review", "approve", "--select", revision, *review_sign
        )
        assert invoke(peer, peer_state, "preview", revision).stdout.startswith(
            b"Ready for acceptance."
        )
        intent = tmp_path / "accept.intent"
        ready = result(
            peer,
            peer_state,
            "preview",
            revision,
            "--author",
            reviewer_file,
            "--write-intent",
            str(intent),
        )
        assert intent.read_bytes() == bytes.fromhex(ready["signing_bytes_hex"])
        accept = (
            "accept",
            str(intent),
            "--signer-socket",
            str(review_socket),
            "--key",
            "accept-note",
        )
        human = invoke(peer, peer_state, *accept).stdout
        assert human.startswith(
            b"Accepted into shared history. Working files stay in place."
        )
        accepted = result(peer, peer_state, *accept)
        assert accepted["record"].encode() in human
        replay = invoke(peer, peer_state, *accept).stdout
        assert replay.startswith(
            b"Replayed acceptance receipt. Working files stay in place."
        )
        assert accepted["record"].encode() in replay
        assert accepted["state"].encode() in replay and b"Accepted snapshot" in replay
        assert result(peer, peer_state, *accept) == accepted
        assert result(peer, peer_state, "status")["accepted"]["state"] == ready["state"]
        assert result(peer, peer_state, "inbox")["proposals"] == []
        accepted_offer = tmp_path / "accepted-history"
        invited = result(peer, peer_state, "invite", str(accepted_offer), *review_sign)
        verify, verify_state = work.with_name("verify"), tmp_path / "verify-state"
        trust_file = tmp_path / "accepted.trust"
        trust_file.write_bytes((invited["clone_trust"] + "\r\n").encode("ascii"))
        opened = invoke(
            tmp_path,
            verify_state,
            "clone",
            str(accepted_offer),
            str(verify),
            "--trust-file",
            str(trust_file),
            "--progress",
            "--json",
        )
        assert json.loads(opened.stdout)["result"]["state"] == accepted["state"]
        progress = opened.stderr.splitlines()
        assert progress[-2].endswith(b"read from the invitation, 0 reused.")
        assert progress[-1] == b"Writing checkout and registering Save #0."
        read_again = invoke(
            verify,
            verify_state,
            "receive",
            str(accepted_offer),
            "--trust-file",
            str(trust_file),
            "--progress",
            "--json",
        )
        assert json.loads(read_again.stdout)["result"]["state"] == accepted["state"]
        assert read_again.stderr.splitlines()[-1].startswith(
            b"Verified objects: 0 read from the invitation, "
        )
        assert result(verify, verify_state, "inbox")["proposals"] == []
        assert (peer / "local").read_text() == "independent edit"
        assert not (peer / "private").exists()
        # The same publication key still describes the original basis after acceptance.
        result(work, state, "review", "approve", "--select", revision, *review_sign)
        result(work, state, *accept)
        assert result(work, state, *setup) == team
        assert result(work, state, "status")["accepted"]["record"] == accepted["record"]
        assert result(work, state, *publish) == shared
        refused = invoke(
            work,
            state,
            "share",
            "1",
            "private",
            *sign,
            "--key",
            "publish",
            "--json",
            code=1,
        )
        assert json.loads(refused.stderr)["code"] == "RequestMismatch"


def test_reject_malformed_openssh_public_keys(tmp_path):
    path = tmp_path / "id.pub"
    for raw in (
        b"ssh-rsa AAAA",
        b"ssh-ed25519 AAAA",
        b"ssh-ed25519 ?!?",
        b"ssh-ed25519 " + base64.b64encode(bytes(51)),
        b"\nkey one\nkey two",
    ):
        path.write_bytes(raw)
        with pytest.raises(ValueError):
            _public_key(str(path))


def test_publication_handoff_inspects_and_signs_the_exact_prepared_save(tmp_path):
    work, _, state = project(tmp_path)
    checklist = work / "checklist.txt"
    checklist.write_text("Confirm packaging.\n")
    (work / "private.txt").write_text("Private customer notes.\n")
    result(work, state, "init")
    review_dir = tmp_path / "reviewer"
    review_dir.mkdir()
    with signer(tmp_path) as (socket, _), signer(review_dir) as (review_socket, _):
        author = str(tmp_path / "signer.pub")
        reviewer = str(review_dir / "signer.pub")
        result(
            work,
            state,
            "team",
            "init",
            "--publisher",
            author,
            "--reviewer",
            reviewer,
            "--signer-socket",
            str(review_socket),
        )
        args = (
            "share",
            "0",
            "checklist.txt",
            "--author",
            author,
            "--key",
            "initial-checklist",
            "--prepare",
        )
        prepared = result(work, state, *args)
        reference = prepared["publication_reference"]
        assert prepared["status"] == "PublicationPrepared"
        assert result(work, state, *args) == prepared
        assert result(work, state, "inbox")["prepared"][0]["reference"] == reference

        # The signer can inspect from outside the author's checkout.
        preview = result(tmp_path, state, "publish", reference)
        assert preview["status"] == "PublicationPreview"
        assert [change["path"] for change in preview["comparison"]["changes"]] == [
            "checklist.txt"
        ]
        assert "+Confirm packaging.\n" in preview["comparison"]["changes"][0]["patch"]
        fingerprint = subprocess.check_output(
            ["ssh-keygen", "-lf", author], timeout=5
        ).split()[1]
        assert preview["author_fingerprint"] == fingerprint.decode()

        offer = tmp_path / "checklist.offer"
        refused = invoke(
            tmp_path, state, "publish", reference, "--offer", str(offer), code=1
        )
        assert b"--offer requires --signer-socket" in refused.stderr
        forged = reference[:-1] + ("0" if reference[-1] != "0" else "1")
        failure = invoke(
            tmp_path,
            state,
            "publish",
            forged,
            "--signer-socket",
            str(socket),
            "--offer",
            str(offer),
            "--json",
            code=1,
        )
        assert json.loads(failure.stderr)["code"] == "IntegrityFailure"
        wrong_agent = invoke(
            tmp_path,
            state,
            "publish",
            reference,
            "--signer-socket",
            str(review_socket),
            "--offer",
            str(offer),
            code=1,
        )
        assert b"SSH signer refused" in wrong_agent.stderr
        assert not offer.exists()

        checklist.write_text("Later private checklist draft.\n")
        result(work, state, "save")
        mismatched = invoke(work, state, args[0], "1", *args[2:], "--json", code=1)
        assert json.loads(mismatched.stderr)["code"] == "RequestMismatch"
        publish = (
            "publish",
            reference,
            "--signer-socket",
            str(socket),
            "--offer",
            str(offer),
        )
        signed = result(tmp_path, state, *publish)
        inbox = result(work, state, "inbox")
        assert inbox["prepared"] == []
        assert inbox["proposals"][0]["record"] == signed["record"]
        assert signed["state"] == preview["state"]
        assert result(tmp_path, state, *publish) == signed
        artifact = offer.read_bytes()
        assert b"Confirm packaging." in artifact
        assert b"Later private checklist draft." not in artifact
        assert b"Private customer notes." not in artifact
        assert checklist.read_text() == "Later private checklist draft.\n"

        pending = result(
            work,
            state,
            "share",
            "1",
            "checklist.txt",
            "--author",
            author,
            "--key",
            "later-checklist",
            "--prepare",
        )["publication_reference"]
        result(
            work,
            state,
            "team",
            "revoke",
            "--publisher",
            author,
            "--signer-socket",
            str(review_socket),
        )
        revoked_inbox = result(work, state, "inbox")
        assert revoked_inbox["prepared"][0]["action"] == "AuthorUnavailable"
        assert revoked_inbox["proposals"][0]["action"] == "AuthorUnavailable"
        refused_offer = tmp_path / "revoked.offer"
        failed = invoke(
            tmp_path,
            state,
            "publish",
            pending,
            "--signer-socket",
            str(socket),
            "--offer",
            str(refused_offer),
            code=1,
        )
        assert b"current authority head changed" in failed.stderr
        assert not refused_offer.exists()
        assert result(tmp_path, state, *publish) == signed
        assert offer.read_bytes() == artifact
