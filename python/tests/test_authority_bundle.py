"""Qualify exact historical and current V2 authority with independent signatures."""

import subprocess

import pytest
from yeokcham import codec
from yeokcham.authority_bundle import EpochId, Permission, verify_authority_bundle
from yeokcham.errors import ContentError
from yeokcham.identities import RepositoryId

REPOSITORY = RepositoryId(b"r" * 32)
ALICE = b"a" * 32
BOB = b"b" * 32
DOMAIN = b"yeokcham/authority/epoch/v2\0"


@pytest.fixture
def epoch_signer(tmp_path):
    key = tmp_path / "root.pem"
    message = tmp_path / "body"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "Ed25519", "-out", key], check=True
    )
    public_key = subprocess.check_output(
        ["openssl", "pkey", "-in", key, "-pubout", "-outform", "DER"], timeout=10
    )[-32:]

    def sign(serial, parent, grants, *, body=None):
        if body is None:
            body = codec.encode(
                {
                    0: 2,
                    1: REPOSITORY.raw,
                    2: None if parent is None else parent.raw,
                    3: serial,
                    4: grants,
                }
            )
        message.write_bytes(DOMAIN + body)
        signature = subprocess.check_output(
            ["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", key, "-in", message],
            timeout=10,
        )
        return codec.encode([body, signature])

    return public_key, sign


def test_revocation_fork_and_historical_signature_authority(epoch_signer):
    root, sign = epoch_signer
    # Independently assembled CBOR for the first authority fact.
    body = (
        b"\xa5\x00\x02\x01\x58\x20"
        + REPOSITORY.raw
        + (b"\x02\xf6\x03\x00\x04\x81\x82\x58\x20" + ALICE + b"\x01")
    )
    genesis = sign(0, None, [], body=body)

    def bundle(*records, repo=REPOSITORY):
        return verify_authority_bundle(
            repository=repo, trusted_root=root, records=records
        )

    original = bundle(genesis)
    (first,) = original.heads
    assert original.admission_key(first, ALICE, Permission.PUBLISH) == ALICE
    with pytest.raises(ContentError, match="exact authority grant"):
        original.admission_key(first, ALICE, Permission.ACCEPT)

    rotated = sign(1, first, [[BOB, 3]])
    current = bundle(rotated, genesis)
    (head,) = current.heads
    assert current.admission_key(head, BOB, Permission.ACCEPT) == BOB
    assert current.historical_key(first, ALICE, Permission.PUBLISH) == ALICE
    with pytest.raises(ContentError, match="head changed"):
        current.admission_key(first, ALICE, Permission.PUBLISH)
    with pytest.raises(ContentError, match="exact authority grant"):
        current.admission_key(head, ALICE, Permission.PUBLISH)

    fork = sign(1, first, [[ALICE, 7]])
    both = bundle(fork, rotated, genesis)
    assert both == bundle(genesis, rotated, fork)
    with pytest.raises(ContentError, match="fork"):
        both.admission_key(head, BOB, Permission.ACCEPT)
    with pytest.raises(ContentError, match="repository mismatch"):
        bundle(genesis, repo=RepositoryId(b"x" * 32))


def test_proof_refuses_gaps_unsorted_keys_and_invalid_signatures(epoch_signer):
    root, sign = epoch_signer
    genesis = sign(0, None, [])

    def bundle(*records):
        return verify_authority_bundle(
            repository=REPOSITORY, trusted_root=root, records=records
        )

    (first,) = bundle(genesis).heads
    for wire, problem in (
        (sign(2, first, []), "serial discontinuity"),
        (sign(1, EpochId(b"x" * 32), []), "missing authority predecessor"),
        (sign(1, first, [[BOB, 1], [ALICE, 1]]), "unsorted"),
        (sign(1, first, [[BOB, 8]]), "unsupported grant"),
        (genesis[:-1] + bytes([genesis[-1] ^ 1]), "did not verify"),
    ):
        with pytest.raises(ContentError, match=problem):
            bundle(genesis, wire)
