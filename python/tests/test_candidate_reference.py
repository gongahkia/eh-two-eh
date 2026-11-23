"""Qualify reference signing and isolated receipt of an exact Save selection."""

from dataclasses import replace

import pytest
from ed25519_fixture import authority_epoch, external_signer
from test_local_cli import REPO, SPACE, cmd, setup
from test_public_projection import state
from yeokcham import content
from yeokcham.acceptance_reference import (
    SignedAcceptance,
    sign_acceptance,
    verify_acceptance,
)
from yeokcham.authority_bundle import (
    verify_authority_bundle,
    verify_authority_extension,
)
from yeokcham.candidate_reference import (
    BasisKind,
    SignedCandidate,
    TopicId,
    VerifiedBasis,
    sign_candidate,
    stage_candidate,
)
from yeokcham.copy_out_recovery_store import CopyOutRecoveryReader
from yeokcham.errors import ContentError
from yeokcham.identities import CaptureId, RecordId, StoredObjectId
from yeokcham.public_projection import Selection
from yeokcham.publication_preview import preview_saved_publication
from yeokcham.snapshot_packet import freeze_snapshot


def test_exact_selected_save_to_external_signature_and_verified_receipt(tmp_path):
    store, work, _ = setup(tmp_path)
    (work / "selected").write_bytes(b"acknowledged")
    (work / "private-name").write_bytes(b"private payload")
    saved = cmd(store, "save", SPACE.hex(), "--key", "candidate")
    (work / "selected").write_bytes(b"later unsaved bytes")

    basis_state, public = state({b"public": (content.Mode.REGULAR, b"baseline")})
    basis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"a" * 32), basis_state)
    topic = TopicId(b"t" * 16)
    root = external_signer(tmp_path / "authority.pem")
    author = external_signer(tmp_path / "author.pem")
    accepter = external_signer(tmp_path / "accepter.pem")
    grants = sorted([[author.public_key, 1], [accepter.public_key, 2]])
    genesis = authority_epoch(root, REPO, 0, None, grants)
    authority = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(genesis,)
    )
    (epoch,) = authority.heads
    with CopyOutRecoveryReader.open(store, REPO) as reader:
        preview = preview_saved_publication(
            reader,
            CaptureId(SPACE, saved["save"]),
            basis=basis.state,
            public=public.get,
            selections=(Selection((b"selected",)),),
        )
        candidate = sign_candidate(
            preview,
            topic=topic,
            previous=None,
            basis=basis,
            authority=authority,
            expected_epoch=epoch,
            signer=author,
        )
        prepared = (
            dict(preview.projection.new_trees)
            | public
            | {
                identity: reader._metadata._files.read(identity)
                for identity in preview.projection.selected_objects
            }
        )
        packet = freeze_snapshot(candidate.intent.state, prepared.get)
    assert candidate.intent.scope == ((b"selected",),)
    assert b"private-name" not in candidate.intent.signing_bytes()
    assert all(b"private payload" not in raw for _, raw in packet.objects)

    def receive(record=candidate, **overrides):
        return stage_candidate(
            record,
            **(
                {
                    "checkpoint": authority.checkpoint,
                    "epochs": (genesis,),
                    "basis": basis,
                    "public": public.get,
                    "packet": packet,
                }
                | overrides
            ),
        )

    verified = receive()
    assert receive() == verified
    tree = content.Verifier(dict(verified.packet.objects).get).snapshot(
        verified.packet.state, max_file_bytes=4096
    )
    assert tree[(b"selected",)].data == b"acknowledged"
    assert tree[(b"public",)].data == b"baseline"
    assert len(tree) == 2

    forged_scope = replace(candidate.intent, scope=((b"public",),))
    with pytest.raises(ContentError, match="scope differs from exact public changes"):
        receive(
            SignedCandidate(
                forged_scope, author.sign_exact(forged_scope.signing_bytes())
            )
        )
    with pytest.raises(ContentError, match="signature did not verify"):
        receive(replace(candidate, signature=bytes(64)))
    with pytest.raises(ContentError, match="basis changed"):
        receive(basis=replace(basis, record=RecordId(b"z" * 32)))
    extra = tuple(
        sorted(
            (*packet.objects, (StoredObjectId(bytes(32)), b"unrelated")),
            key=lambda row: row[0].raw,
        )
    )
    with pytest.raises(ContentError, match="outside the authorized closure"):
        receive(packet=replace(packet, objects=extra))

    successor_intent = replace(candidate.intent, previous=verified.identity)
    successor_record = SignedCandidate(
        successor_intent, author.sign_exact(successor_intent.signing_bytes())
    )
    with pytest.raises(ContentError, match="predecessor changed"):
        receive(successor_record)
    other = receive(successor_record, predecessor=verified)
    assert other.intent == successor_intent
    with pytest.raises(ContentError, match="predecessor changed"):
        receive(
            successor_record,
            predecessor=replace(
                verified, intent=replace(verified.intent, topic=TopicId(bytes(16)))
            ),
        )

    successor = authority_epoch(root, REPO, 1, epoch, [])
    revocation = verify_authority_extension(authority.checkpoint, (genesis, successor))
    with pytest.raises(ContentError, match="omits a locally recorded head"):
        receive(checkpoint=revocation.checkpoint)
    with pytest.raises(ContentError, match="head changed"):
        receive(checkpoint=revocation.checkpoint, epochs=(genesis, successor))

    def accept(signer):
        return sign_acceptance(
            current=basis,
            selected=verified,
            authority=authority,
            expected_epoch=epoch,
            signer=signer,
        )

    with pytest.raises(ContentError, match="no exact authority grant"):
        accept(author)
    accepted = accept(accepter)
    assert accepted.intent.selected == verified.identity
    assert accepted.intent.selected != other.identity
    assert accepted.intent.result == verified.packet.state == other.packet.state

    def check_acceptance(record=accepted, **overrides):
        return verify_acceptance(
            record,
            **(
                {
                    "current": basis,
                    "selected": verified,
                    "checkpoint": authority.checkpoint,
                    "epochs": (genesis,),
                }
                | overrides
            ),
        )

    assert check_acceptance() == accepted.intent
    assert check_acceptance() == accepted.intent
    with pytest.raises(ContentError, match="exact selected candidate"):
        check_acceptance(selected=other)
    with pytest.raises(ContentError, match="exact accepted State"):
        check_acceptance(current=replace(basis, record=RecordId(bytes(32))))
    wrong = replace(accepted.intent, result=basis.state)
    with pytest.raises(ContentError, match="exact selected candidate"):
        check_acceptance(
            SignedAcceptance(wrong, accepter.sign_exact(wrong.signing_bytes()))
        )
    with pytest.raises(ContentError, match="head changed"):
        check_acceptance(checkpoint=revocation.checkpoint, epochs=(genesis, successor))
    assert (work / "selected").read_bytes() == b"later unsaved bytes"
    assert (work / "private-name").read_bytes() == b"private payload"
