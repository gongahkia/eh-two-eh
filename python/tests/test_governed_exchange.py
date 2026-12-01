"""Clone only reviewed accepted facts and their original decision cuts."""

import json
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from unittest.mock import patch

import pytest
from ed25519_fixture import authority_epoch, external_signer
from test_contextual_cli import invoke, result
from test_public_projection import state
from test_reference_workflow import cli
from test_restore_executor_qualification import REPO, SPACE, attached
from yeokcham import content
from yeokcham.authority_bundle import verify_authority_bundle
from yeokcham.candidate_reference import BasisKind, TopicId, VerifiedBasis
from yeokcham.cli import main
from yeokcham.clone_reference import CloneReference
from yeokcham.errors import ContentError
from yeokcham.governed_workflow_store import GovernedWorkflowStore
from yeokcham.identities import RecordId
from yeokcham.object_files import StoreError
from yeokcham.public_projection import Selection
from yeokcham.reference_incremental_io import open_incremental, write_incremental
from yeokcham.review_policy import DecisionKind, PrincipalId
from yeokcham.review_proof import ReviewProof
from yeokcham.review_reference import ReviewRoster, ReviewStatement
from yeokcham.review_workflow_store import RequiredReview
from yeokcham.snapshot_packet import freeze_snapshot


@pytest.mark.parametrize("count", [1, 2])
def test_governed_exchange_binds_the_review_cut_and_policy_chain(tmp_path, count):
    root, author, reviewer = (
        external_signer(tmp_path / label) for label in ("root", "author", "reviewer")
    )
    epoch_wire = authority_epoch(
        root, REPO, 0, None, sorted([[author.public_key, 1], [reviewer.public_key, 6]])
    )
    authority = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(epoch_wire,)
    )
    epoch = authority.heads[0]
    roster = ReviewRoster(
        REPO,
        epoch,
        tuple(
            sorted(
                (
                    (author.public_key, PrincipalId(b"a" * 32)),
                    (reviewer.public_key, PrincipalId(b"r" * 32)),
                )
            )
        ),
    )
    policy = RequiredReview(None, roster, 1)
    policy_sig = root.sign_exact(policy.signing_bytes())
    snapshot, objects = state({b"base": (content.Mode.REGULAR, b"public")})
    genesis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"g" * 32), snapshot)
    bundle = tmp_path / "offer"
    profile = "governed-workflow"
    with attached(tmp_path / "source", store_type=GovernedWorkflowStore) as (
        source,
        path,
        work,
        _,
    ):
        source.set_authority(root.public_key, (epoch_wire,))
        source.seed(genesis, freeze_snapshot(snapshot, objects.get))
        source.set_review_policy(policy, policy_sig)
        ids = []
        (work / "scratch").write_bytes(b"unpublished private work")
        for letter in (b"a", b"b")[:count]:
            (work / letter.decode()).write_bytes(letter)
            saved = source.save_attached(SPACE, letter)
            source.reserve(
                saved.capture,
                letter,
                topic=TopicId(letter * 16),
                previous=None,
                basis=genesis,
                selections=(Selection((letter,)),),
                epoch=epoch,
                author=author.public_key,
            )
            ids.append(source.publish(SPACE, letter, author).identity)
        ids = tuple(sorted(ids, key=lambda item: item.raw))
        subject, actual_roster = source.review_material(ids)
        assert actual_roster == roster
        select = tuple(value for item in ids for value in ("--select", item.hex()))

        def preview():
            return cli(
                path,
                "workflow-status",
                *select,
                "--epoch",
                epoch.hex(),
                "--author",
                reviewer.public_key.hex(),
                profile=profile,
            )

        first = preview()

        def decide(kind, serial, parents=(), clears=None):
            statement = ReviewStatement(
                roster.identity,
                reviewer.public_key,
                subject,
                kind,
                serial,
                parents,
                clears,
            )
            return source.record_review(
                statement,
                reviewer.sign_exact(statement.signing_bytes()),
                selected=ids if count == 2 else None,
            )

        blocker = decide(DecisionKind.BLOCK, 0)
        cleared = decide(DecisionKind.CLEAR, 1, (blocker,), blocker)
        approved = decide(DecisionKind.APPROVE, 2, (cleared,))
        ready = preview()
        assert (
            ready["review_request"] == first["review_request"] == subject.request.hex()
        )
        assert ready["review_context"] != first["review_context"]
        intent, signature = tmp_path / "intent", tmp_path / "signature"

        def accept(previewed, rc=0):
            raw = bytes.fromhex(previewed["signing_bytes_hex"])
            intent.write_bytes(raw)
            signature.write_bytes(reviewer.sign_exact(raw))
            return cli(
                path,
                "workflow-accept",
                intent,
                "--signature",
                signature,
                "--key",
                "accept",
                profile=profile,
                rc=rc,
            )

        assert accept(first, rc=1)["code"] == "IntegrityFailure"
        accepted = accept(ready)
        assert accept(ready) == accepted
        record = RecordId.from_hex(accepted["record"])
        active_policy = RequiredReview(policy.identity, roster, 2)
        source.set_review_policy(
            active_policy, root.sign_exact(active_policy.signing_bytes())
        )
        write_incremental(bundle, source, record, reviewer)

    pins = {
        "root": root.public_key,
        "record": record,
        "epoch": epoch,
        "policy": active_policy.identity,
    }
    destination = tmp_path / "clone"
    cli(destination, "init", profile=profile)
    with (
        open_incremental(str(bundle)) as (header, fetch),
        GovernedWorkflowStore.open(destination, REPO) as clone,
    ):
        assert header.governance is not None
        evidence = header.governance
        assert len(evidence.policies) == 2
        ((identity, proof),) = evidence.receipts
        decoded = ReviewProof.decode(proof)
        assert identity == record and {row[0] for row in decoded.decisions} == {
            approved,
            blocker,
            cleared,
        }
        assert decoded.policy == policy.identity

        def forbidden_fetch(_):
            pytest.fail("invalid governance reached object transfer")

        with pytest.raises(ContentError, match="pinned policy"):
            clone.receive_incremental(
                header, forbidden_fetch, **(pins | {"policy": policy.identity})
            )
        with pytest.raises(ContentError, match="exactly the accepted records"):
            clone.receive_incremental(
                replace(header, governance=replace(evidence, receipts=())),
                forbidden_fetch,
                **pins,
            )
        changed = replace(
            decoded,
            decisions=tuple(row for row in decoded.decisions if row[0] != blocker),
        ).encode()
        with pytest.raises(ContentError, match="signed acceptance"):
            clone.receive_incremental(
                replace(
                    header, governance=replace(evidence, receipts=((record, changed),))
                ),
                forbidden_fetch,
                **pins,
            )
        with clone._metadata._connection() as db:
            assert db.execute("SELECT 1 FROM workflow_policy").fetchone() is None
        if count == 2:

            def cut(event):
                if event == "workflow-history-before-commit":
                    raise RuntimeError("interrupted governed receipt")

            clone._metadata.fault = cut
            with pytest.raises(RuntimeError, match="interrupted governed receipt"):
                clone.receive_incremental(header, fetch, **pins)
            with clone._metadata._connection() as db:
                for table in (
                    "workflow_authority",
                    "workflow_policy",
                    "workflow_review_receipt",
                    "workflow_branch",
                ):
                    assert db.execute(f"SELECT 1 FROM {table}").fetchone() is None

    receive = (
        "workflow-receive",
        bundle,
        "--history",
        "--incremental",
        "--record",
        record.hex(),
        "--root",
        root.public_key.hex(),
        "--epoch",
        epoch.hex(),
        "--policy",
        active_policy.identity.hex(),
    )
    assert cli(destination, *receive, profile=profile)["record"] == record.hex()
    assert cli(destination, "space-list", profile=profile)["spaces"] == []
    if count == 2:
        projects = tmp_path / "projects"
        projects.mkdir(mode=0o700)
        work, state_dir = projects / "peer", tmp_path / "peer-state"
        clone_args = (
            "clone",
            str(bundle),
            str(work),
            "--repository-id",
            REPO.hex(),
            "--root",
            root.public_key.hex(),
            "--epoch",
            epoch.hex(),
            "--record",
            record.hex(),
            "--policy",
        )
        denied = invoke(tmp_path, state_dir, *clone_args, policy.identity.hex(), code=1)
        assert b"pinned policy" in denied.stderr and not work.exists()
        trust = str(
            CloneReference(REPO, root.public_key, epoch, record, active_policy.identity)
        )
        output = StringIO()
        with (
            redirect_stdout(output),
            patch(
                "yeokcham.reference_workflow_cli.ssh_agent_signer",
                return_value=reviewer,
            ),
        ):
            assert (
                main(
                    [
                        "--store",
                        str(path),
                        "--repository",
                        REPO.hex(),
                        "--profile",
                        profile,
                        "workflow-offer",
                        record.hex(),
                        str(bundle),
                        "--history",
                        "--incremental",
                        "--author",
                        reviewer.public_key.hex(),
                        "--signer-socket",
                        "test-socket",
                        "--json",
                    ]
                )
                == 0
            )
        assert json.loads(output.getvalue())["result"]["clone_trust"] == trust
        flags = ("clone", str(bundle), str(work), "--trust")
        denied = invoke(
            tmp_path, state_dir, *flags, trust[:-64] + policy.identity.hex(), code=1
        )
        assert b"pinned policy" in denied.stderr and not work.exists()
        invoke(
            tmp_path, state_dir, *flags, trust, "--root", root.public_key.hex(), code=2
        )
        received = result(tmp_path, state_dir, *flags, trust)
        assert received["record"] == record.hex()
        assert sorted(item.name for item in work.iterdir()) == [
            ".yeokcham-v2",
            "a",
            "b",
            "base",
        ]
        (work / "scratch").write_bytes(b"receiver private work")
        assert (
            result(tmp_path, state_dir, *clone_args, active_policy.identity.hex())
            == received
        )
        assert (work / "scratch").read_bytes() == b"receiver private work"
        assert result(work, state_dir, "status")["accepted"]["record"] == record.hex()
    with GovernedWorkflowStore.open(destination, REPO) as clone:

        def no_private_bytes(_, raw):
            assert b"unpublished private work" not in raw

        retained = clone.offer_incremental(record, reviewer, no_private_bytes)
        assert retained.checkpoint == header.checkpoint
        assert retained.signature == header.signature
        assert retained.authority == header.authority
        assert retained.governance == header.governance
        assert header.controls == ()
        assert {row.identity.hex(): row.wire for row in retained.controls} == {
            path.name: path.read_bytes() for path in (bundle / "controls").iterdir()
        }
        next_policy = RequiredReview(active_policy.identity, roster, 1)
        clone.set_review_policy(
            next_policy, root.sign_exact(next_policy.signing_bytes())
        )
        with (
            open_incremental(str(bundle)) as (incoming, fetch),
            pytest.raises(StoreError, match="locally pinned policy"),
        ):
            clone.receive_incremental(incoming, fetch, **pins)

    if count == 2:
        behind = tmp_path / "established-peer"
        with GovernedWorkflowStore.initialize(behind, REPO) as peer:
            peer.set_authority(root.public_key, (epoch_wire,))
            peer.seed(genesis, freeze_snapshot(snapshot, objects.get))
            peer.set_review_policy(policy, policy_sig)
        assert cli(behind, *receive, profile=profile)["record"] == genesis.record.hex()
        assert cli(behind, "workflow-status", profile=profile)["status"] == "Behind"
        preview = cli(
            behind,
            "workflow-status",
            "--reconcile",
            "--epoch",
            epoch.hex(),
            "--author",
            reviewer.public_key.hex(),
            profile=profile,
        )
        exact = bytes.fromhex(preview["signing_bytes_hex"])
        intent.write_bytes(exact)
        signature.write_bytes(reviewer.sign_exact(exact))
        advanced = cli(
            behind,
            "workflow-accept",
            intent,
            "--signature",
            signature,
            "--key",
            "advance",
            profile=profile,
        )
        assert advanced == accepted
        with GovernedWorkflowStore.open(behind, REPO) as peer:
            assert (
                peer.offer_incremental(record, reviewer, no_private_bytes) == retained
            )
