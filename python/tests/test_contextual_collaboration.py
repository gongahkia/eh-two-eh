"""Exercise two independent installations through the user-facing commands."""

import base64
import json

import pytest
from ed25519_fixture import authority_epoch, external_signer
from test_cli_backup import signer
from test_contextual_cli import invoke, project, result
from yeokcham.authority_bundle import verify_authority_bundle
from yeokcham.identities import RecordId, RepositoryId
from yeokcham.reference_workflow_cli import _public_key
from yeokcham.review_policy import PrincipalId
from yeokcham.review_reference import ReviewRoster
from yeokcham.review_workflow_store import RequiredReview


def test_share_receive_review_and_accept_from_two_workspaces(tmp_path):
    work, _, state = project(tmp_path)
    init = json.loads(invoke(work, state, "init", "--json").stdout)
    repo = RepositoryId.from_hex(init["repository"])
    genesis = RecordId(b"g" * 32)
    root = external_signer(tmp_path / "root.pem")
    reviewer_dir = tmp_path / "r"
    reviewer_dir.mkdir()
    with (
        signer(tmp_path) as (socket, public),
        signer(reviewer_dir) as (review_socket, reviewer),
    ):
        key = bytes.fromhex(public)
        wire = authority_epoch(
            root, repo, 0, None, sorted([[key, 1], [bytes.fromhex(reviewer), 6]])
        )
        epoch = verify_authority_bundle(
            repository=repo, trusted_root=root.public_key, records=(wire,)
        ).heads[0]
        epoch_file = tmp_path / "epoch"
        epoch_file.write_bytes(wire)
        result(
            work,
            state,
            "workflow-pin-authority",
            root.public_key.hex(),
            str(epoch_file),
        )
        result(work, state, "workflow-seed", "--save", "0", "--record", genesis.hex())
        policy = RequiredReview(
            None,
            ReviewRoster(
                repo,
                epoch,
                tuple(
                    sorted(
                        (
                            (key, PrincipalId(b"p" * 32)),
                            (bytes.fromhex(reviewer), PrincipalId(b"r" * 32)),
                        )
                    )
                ),
            ),
            1,
        )
        policy_file, sig_file = tmp_path / "policy", tmp_path / "policy.sig"
        policy_file.write_bytes(policy.signing_bytes())
        sig_file.write_bytes(root.sign_exact(policy.signing_bytes()))
        result(
            work,
            state,
            "workflow-policy",
            str(policy_file),
            "--signature",
            str(sig_file),
        )
        author_file = str(tmp_path / "signer.pub")
        reviewer_file = str(reviewer_dir / "signer.pub")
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
        assert result(peer, peer_state, "status")["accepted"]["record"] == genesis.hex()
        assert (peer / "story").read_text() == "first\n"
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
        assert (
            b"-first\n+for review"
            in invoke(peer, peer_state, "preview", revision).stdout
        )
        result(
            peer, peer_state, "review", "approve", "--select", revision, *review_sign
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
        accepted = result(peer, peer_state, *accept)
        assert result(peer, peer_state, *accept) == accepted
        assert result(peer, peer_state, "status")["accepted"]["state"] == ready["state"]
        assert (peer / "local").read_text() == "independent edit"
        assert not (peer / "private").exists()
        # The same publication key still describes the original basis after acceptance.
        result(work, state, "review", "approve", "--select", revision, *review_sign)
        result(work, state, *accept)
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
