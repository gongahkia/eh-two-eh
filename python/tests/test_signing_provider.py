"""Qualify detached Ed25519 with an independent process holding a disposable key."""

import subprocess

import pytest
from yeokcham import codec
from yeokcham.errors import Code, ContentError
from yeokcham.signing_provider import ExternalEd25519Signer, verify_ed25519


def test_external_provider_exact_bytes_and_refusals(tmp_path):
    key_path = tmp_path / "external-key.pem"
    source = tmp_path / "request"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "Ed25519", "-out", key_path], check=True
    )
    spki = subprocess.check_output(
        ["openssl", "pkey", "-in", key_path, "-pubout", "-outform", "DER"]
    )
    assert spki[:12] == bytes.fromhex("302a300506032b6570032100")
    public_key = spki[12:]
    calls = []

    def request(message):
        calls.append(message)
        source.write_bytes(message)
        return subprocess.check_output(
            [
                "openssl",
                "pkeyutl",
                "-sign",
                "-rawin",
                "-inkey",
                key_path,
                "-in",
                source,
            ],
            timeout=10,
        )

    domain = b"yeokcham/qualification/v2-authority\0"
    body = codec.encode({0: 2, 1: b"r" * 32, 2: b"body\0bytes"})
    message = domain + body
    signature = ExternalEd25519Signer(public_key, request).sign_exact(message)
    assert calls == [message] and source.read_bytes() == message
    verify_ed25519(public_key, message, signature)

    for altered in (
        domain.rstrip(b"\0") + body,
        b"yeokcham/qualification/v1-authority\0" + body,
        domain + codec.encode({0: 2, 1: b"q" * 32, 2: b"body\0bytes"}),
    ):
        with pytest.raises(ContentError) as invalid:
            verify_ed25519(public_key, altered, signature)
        assert invalid.value.code is Code.INTEGRITY

    with pytest.raises(ContentError, match="did not verify"):
        ExternalEd25519Signer(public_key, lambda _: signature).sign_exact(
            message + b"x"
        )
    with pytest.raises(ContentError, match="64-byte"):
        ExternalEd25519Signer(public_key, lambda _: signature[:63]).sign_exact(message)
    with pytest.raises(ContentError, match="32-byte"):
        ExternalEd25519Signer(public_key[:31], request).sign_exact(message)
    with pytest.raises(ContentError, match="input budget"):
        ExternalEd25519Signer(public_key, request).sign_exact(bytes(9 * 1024 * 1024))
    assert calls == [message]

    def disconnected(_):
        raise TimeoutError("test provider interrupted")

    with pytest.raises(ContentError) as unavailable:
        ExternalEd25519Signer(public_key, disconnected).sign_exact(message)
    assert unavailable.value.code is Code.UNAVAILABLE


def test_verifies_independent_ed25519_empty_message_vector():
    # RFC 8032 section 7.1, test 1.
    key = bytes.fromhex(
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
    )
    signature = bytes.fromhex(
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
    )
    verify_ed25519(key, b"", signature)
    with pytest.raises(ContentError, match="did not verify"):
        verify_ed25519(bytes(32), b"", signature)
