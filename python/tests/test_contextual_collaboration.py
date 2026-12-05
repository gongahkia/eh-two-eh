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
