"""Qualify detached Ed25519 with an independent process holding a disposable key."""

import base64
import os
import shutil
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from yeokcham import codec
from yeokcham.errors import Code, ContentError
from yeokcham.signing_provider import ExternalEd25519Signer, verify_ed25519
from yeokcham.ssh_agent_signer import ssh_agent_signer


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


@pytest.mark.skipif(
    any(
        shutil.which(command) is None
        for command in ("ssh-agent", "ssh-add", "ssh-keygen")
    ),
    reason="OpenSSH tools unavailable",
)
def test_explicit_openssh_capability_uses_a_separately_unlocked_key(tmp_path):
    key = tmp_path / "protected"
    subprocess.run(
        [
            "ssh-keygen",
            "-q",
            "-t",
            "ed25519",
            "-N",
            "fixture-passphrase",
            "-f",
            str(key),
        ],
        check=True,
        timeout=20,
    )
    public = base64.b64decode(key.with_suffix(".pub").read_bytes().split()[1])[-32:]
    ask = tmp_path / "askpass"
    ask.write_text("#!/bin/sh\nprintf '%s\\n' fixture-passphrase\n")
    ask.chmod(0o700)
    message = b"yeokcham/qualification/ssh-agent/v2\0" + bytes(range(256))
    with TemporaryDirectory(prefix="yeok-ssh-", dir="/tmp") as scratch:
        endpoint = Path(scratch) / "socket"
        worker = subprocess.Popen(
            ["ssh-agent", "-D", "-a", str(endpoint)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 5
            while not endpoint.is_socket():
                assert worker.poll() is None and time.monotonic() < deadline
                time.sleep(0.01)
            signer = ssh_agent_signer(endpoint, public)
            with pytest.raises(ContentError, match="refused"):
                signer.sign_exact(message)
            subprocess.run(
                ["ssh-add", str(key)],
                env=os.environ
                | {
                    "SSH_AUTH_SOCK": str(endpoint),
                    "SSH_ASKPASS": str(ask),
                    "SSH_ASKPASS_REQUIRE": "force",
                },
                stdin=subprocess.DEVNULL,
                check=True,
                timeout=20,
            )
            signature = signer.sign_exact(message)
            verify_ed25519(public, message, signature)
            with pytest.raises(ContentError, match="did not verify"):
                verify_ed25519(public, message + b"changed", signature)
            with pytest.raises(ContentError, match="SSH signing budget"):
                signer.sign_exact(bytes(256 * 1024))
            with pytest.raises(ContentError, match="refused"):
                ssh_agent_signer(endpoint, bytes(32)).sign_exact(message)
        finally:
            worker.terminate()
            worker.wait(timeout=10)
        with pytest.raises(ContentError, match="unavailable"):
            signer.sign_exact(message)
