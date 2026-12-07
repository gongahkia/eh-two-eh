"""Verify exact bytes returned by an externally held Ed25519 signer."""

import ctypes
import platform
import sys
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache

from .errors import Code, ContentError, require

_MAX_SIGNING_INPUT = 8 * 1024 * 1024 + 128


@cache
def _sodium() -> ctypes.CDLL:
    if sys.platform == "darwin":
        prefix = "/opt/homebrew" if platform.machine() == "arm64" else "/usr/local"
        library = f"{prefix}/opt/libsodium/lib/libsodium.dylib"
        install = f"Run brew install libsodium. Expected {library}."
    else:
        library = "libsodium.so.26"
        install = "Install the libsodium build providing libsodium.so.26."
    try:
        provider = ctypes.CDLL(library)
        provider.sodium_init.argtypes = []
        provider.sodium_init.restype = ctypes.c_int
        verify = provider.crypto_sign_verify_detached
    except (OSError, AttributeError) as error:
        raise ContentError(
            Code.UNAVAILABLE,
            f"Ed25519 verifier unavailable. {install}",
        ) from error
    require(
        provider.sodium_init() >= 0, Code.UNAVAILABLE, "Ed25519 verifier refused init"
    )
    verify.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_ulonglong,
        ctypes.c_char_p,
    ]
    verify.restype = ctypes.c_int
    return provider


def _inputs(public_key: bytes, message: bytes) -> None:
    require(
        type(public_key) is bytes and len(public_key) == 32,
        Code.INVALID_CONTENT,
        "expected a raw 32-byte Ed25519 public key",
    )
    require(
        type(message) is bytes, Code.INVALID_CONTENT, "expected exact signing bytes"
    )
    require(
        len(message) <= _MAX_SIGNING_INPUT, Code.RESOURCE_LIMIT, "signing input budget"
    )


def verify_ed25519(public_key: bytes, message: bytes, signature: bytes) -> None:
    _inputs(public_key, message)
    require(
        type(signature) is bytes and len(signature) == 64,
        Code.INVALID_CONTENT,
        "expected a raw 64-byte Ed25519 signature",
    )
    require(
        _sodium().crypto_sign_verify_detached(
            signature, message, len(message), public_key
        )
        == 0,
        Code.INTEGRITY,
        "Ed25519 signature did not verify for the exact input and key",
    )


@dataclass(frozen=True)
class ExternalEd25519Signer:
    public_key: bytes
    request_signature: Callable[[bytes], bytes]

    def sign_exact(self, message: bytes) -> bytes:
        """Require a usable verifier before dispatch and validate the returned signature."""
        _inputs(self.public_key, message)
        _sodium()
        try:
            signature = self.request_signature(message)
        except OSError as error:
            raise ContentError(
                Code.UNAVAILABLE, "external Ed25519 signer unavailable"
            ) from error
        verify_ed25519(self.public_key, message, signature)
        return signature
