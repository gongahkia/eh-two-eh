"""Qualify signed membership scope and exact distinct-principal review."""

from dataclasses import replace

import pytest
from ed25519_fixture import authority_epoch, external_signer
from test_local_cli import REPO
from yeokcham.authority_bundle import (
    verify_authority_bundle,
    verify_authority_extension,
)
from yeokcham.errors import ContentError
from yeokcham.identities import RecordId, RepositoryId
from yeokcham.review_policy import (
    DecisionKind,
    PrincipalId,
    ReviewSubject,
    assess_reviews,
)
from yeokcham.review_reference import (
    ReviewRoster,
    ReviewStatement,
    verify_review_roster,
    verify_review_statement,
)


def test_review_checks_exact_roster_subject_and_distinct_principals(tmp_path):
    issuer = external_signer(tmp_path / "issuer.pem")
    first = external_signer(tmp_path / "first.pem")
    second = external_signer(tmp_path / "second.pem")
    unknown = external_signer(tmp_path / "unknown.pem")
    person = PrincipalId(b"p" * 32)

    genesis = authority_epoch(issuer, REPO, 0, None, [])
    authority = verify_authority_bundle(
        repository=REPO, trusted_root=issuer.public_key, records=(genesis,)
    )
    (epoch,) = authority.heads
    roster = ReviewRoster(
        REPO,
        epoch,
        tuple(sorted((device.public_key, person) for device in (first, second))),
    )
    roster_sig = issuer.sign_exact(roster.signing_bytes())

    def verify_membership(candidate=roster, signature=roster_sig, **options):
        return verify_review_roster(
            candidate,
            signature,
            **(
                {
                    "expected": roster.identity,
                    "checkpoint": authority.checkpoint,
                    "epochs": (genesis,),
                }
                | options
            ),
        )

    verified = verify_membership()
    with pytest.raises(ContentError, match="signature did not verify"):
        verify_membership(signature=unknown.sign_exact(roster.signing_bytes()))
    with pytest.raises(ContentError, match="pinned current roster"):
        verify_membership(candidate=replace(roster, repository=RepositoryId(b"x" * 32)))
    with pytest.raises(ContentError, match="one principal and canonical order"):
        verify_membership(candidate=replace(roster, devices=(roster.devices[0],) * 2))
    next_wire = authority_epoch(issuer, REPO, 1, epoch, [])
    changed = verify_authority_extension(authority.checkpoint, (genesis, next_wire))
    with pytest.raises(ContentError, match="omits a locally recorded head"):
        verify_membership(checkpoint=changed.checkpoint)
    with pytest.raises(ContentError, match="pinned current roster"):
        verify_membership(checkpoint=changed.checkpoint, epochs=(genesis, next_wire))

    subject = ReviewSubject(
        RecordId(b"r" * 32),
        RecordId(b"v" * 32),
        RecordId(b"c" * 32),
        frozenset({PrincipalId(b"a" * 32)}),
    )

    def statement(signer):
        return ReviewStatement(
            verified.identity,
            signer.public_key,
            subject,
            DecisionKind.APPROVE,
            0,
            (),
        )

    def verify(device, signed=None, expected=subject, signature=None):
        signed = statement(device) if signed is None else signed
        return verify_review_statement(
            signed,
            device.sign_exact(signed.signing_bytes())
            if signature is None
            else signature,
            verified_roster=verified,
            expected=expected,
        )

    approvals = tuple(verify(device) for device in (first, second))
    assert approvals[0].identity != approvals[1].identity
    result = assess_reviews(
        current=subject,
        required_counts=(2,),
        members=frozenset({person}),
        decisions=approvals,
    )
    assert result.approved_by == (person,) and not result.eligible
    with pytest.raises(ContentError, match="unlisted"):
        verify(unknown)
    with pytest.raises(ContentError, match="signature did not verify"):
        verify(first, signature=second.sign_exact(statement(first).signing_bytes()))
    for updated in (
        replace(subject, version=RecordId(b"w" * 32)),
        replace(subject, context=RecordId(b"z" * 32)),
        replace(subject, authors=frozenset({person})),
    ):
        with pytest.raises(ContentError, match="exact roster or subject"):
            verify(first, expected=updated)
