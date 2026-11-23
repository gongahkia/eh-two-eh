"""Independent external signing for disposable reference fixtures."""

import subprocess
from tempfile import NamedTemporaryFile

from yeokcham import codec
from yeokcham.signing_provider import ExternalEd25519Signer


def external_signer(key):
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "Ed25519", "-out", key],
        timeout=10,
        check=True,
    )
    public = subprocess.check_output(
        ["openssl", "pkey", "-in", key, "-pubout", "-outform", "DER"], timeout=10
    )[-32:]

    def sign(body):
        with NamedTemporaryFile(dir=key.parent) as message:
            message.write(body)
            message.flush()
            return subprocess.check_output(
                [
                    "openssl",
                    "pkeyutl",
                    "-sign",
                    "-rawin",
                    "-inkey",
                    key,
                    "-in",
                    message.name,
                ],
                timeout=10,
            )

    return ExternalEd25519Signer(public, sign)


def authority_epoch(signer, repository, serial, parent, grants):
    body = codec.encode(
        {
            0: 2,
            1: repository.raw,
            2: None if parent is None else parent.raw,
            3: serial,
            4: grants,
        }
    )
    return codec.encode(
        [body, signer.sign_exact(b"yeokcham/authority/epoch/v2\0" + body)]
    )
