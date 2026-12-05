"""Use an explicitly selected local OpenSSH signing capability."""

import base64
import hashlib
import os
import socket
import struct
from pathlib import Path
from time import monotonic

from .errors import Code, require
from .signing_provider import ExternalEd25519Signer

_KEY_TYPE = b"ssh-ed25519"
_MAX_REQUEST = 256 * 1024


def _string(raw: bytes) -> bytes:
    return len(raw).to_bytes(4, "big") + raw


OPENSSH_ED25519_PREFIX = _string(_KEY_TYPE) + (32).to_bytes(4, "big")


def openssh_fingerprint(public_key: bytes) -> str:
    digest = hashlib.sha256(OPENSSH_ED25519_PREFIX + public_key).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


def ssh_agent_signer(path: Path, public_key: bytes) -> ExternalEd25519Signer:
    """Sign raw Ed25519 messages over the local agent protocol."""
    require(path.is_absolute(), Code.INVALID_CONTENT, "signer socket must be absolute")

    def sign(message: bytes) -> bytes:
        key = _string(_KEY_TYPE) + _string(public_key)
        body = b"\x0d" + _string(key) + _string(message) + bytes(4)
        require(len(body) <= _MAX_REQUEST, Code.RESOURCE_LIMIT, "SSH signing budget")
        shape = _string(_KEY_TYPE) + (64).to_bytes(4, "big")
        expected = b"\x0e" + (len(shape) + 64).to_bytes(4, "big") + shape
        deadline = monotonic() + 30
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as agent:
            agent.settimeout(30)
            agent.connect(str(path))
            peer = struct.Struct("3i")
            _, uid, _ = peer.unpack(
                agent.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, peer.size)
            )
            require(uid == os.geteuid(), Code.UNAVAILABLE, "signer socket peer owner")
            agent.sendall(_string(body))

            def read(size: int) -> bytes:
                result = bytearray()
                while len(result) < size:
                    remaining = deadline - monotonic()
                    require(remaining > 0, Code.UNAVAILABLE, "SSH signer timed out")
                    agent.settimeout(remaining)
                    part = agent.recv(size - len(result))
                    require(
                        bool(part), Code.INVALID_ENCODING, "truncated SSH signer reply"
                    )
                    result.extend(part)
                return bytes(result)

            size = int.from_bytes(read(4), "big")
            require(
                size in (1, len(expected) + 64),
                Code.INVALID_ENCODING,
                "unexpected SSH signer reply size",
            )
            reply = read(size)
            require(
                reply != b"\x05", Code.UNAVAILABLE, "SSH signer refused the request"
            )
            require(
                reply.startswith(expected),
                Code.INVALID_ENCODING,
                "expected an exact Ed25519 SSH signer reply",
            )
            return reply[len(expected) :]

    return ExternalEd25519Signer(public_key, sign)
