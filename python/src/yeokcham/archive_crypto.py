"""Reference encryption envelope for one bounded private archive blob."""

import ctypes
import hashlib
import os
from dataclasses import dataclass
from enum import IntEnum
from functools import cache

from . import codec
from .errors import Code, ContentError, require
from .identities import Identity, RepositoryId
from .signing_provider import _sodium

_MAX_BLOB = 8 * 1024 * 1024
_DOMAIN = b"yeokcham/private-archive/blob/v2\0"


class AccountId(Identity):
    pass


class ArchiveEpochId(Identity):
    pass


class ArchiveBlobKind(IntEnum):
    OBJECT = 1
    INDEX = 2
    MANIFEST = 3
    RECOVERY_KEY = 4


@dataclass(frozen=True)
class ArchiveScope:
    account: AccountId
    repository: RepositoryId
    epoch: ArchiveEpochId
    kind: ArchiveBlobKind

    def header(self, size: int, nonce: bytes) -> bytes:
        if (
            type(self.account) is not AccountId
            or type(self.repository) is not RepositoryId
            or type(self.epoch) is not ArchiveEpochId
            or type(self.kind) is not ArchiveBlobKind
        ):
            raise TypeError("exact private archive scope required")
        return codec.encode(
            [
                2,
                self.account.raw,
                self.repository.raw,
                self.epoch.raw,
                int(self.kind),
                size,
                nonce,
            ]
        )


@cache
def _aead() -> ctypes.CDLL:
    library = _sodium()
    pointer, size, data = ctypes.c_void_p, ctypes.c_ulonglong, ctypes.c_char_p
    try:
        encrypt = library.crypto_aead_xchacha20poly1305_ietf_encrypt
        decrypt = library.crypto_aead_xchacha20poly1305_ietf_decrypt
    except AttributeError as error:
        raise ContentError(
            Code.UNAVAILABLE, "XChaCha20-Poly1305 provider unavailable"
        ) from error
    encrypt.argtypes = [pointer, pointer, data, size, data, size, pointer, data, data]
    decrypt.argtypes = [pointer, pointer, pointer, data, size, data, size, data, data]
    encrypt.restype = decrypt.restype = ctypes.c_int
    return library


def _key(key: bytes) -> None:
    require(
        type(key) is bytes and len(key) == 32,
        Code.INVALID_CONTENT,
        "expected a 32-byte archive epoch key",
    )


def _digest(data: bytes) -> bytes:
    return hashlib.sha256(_DOMAIN + data).digest()


def seal_archive_blob(scope: ArchiveScope, key: bytes, payload: bytes) -> bytes:
    """Seal one prepared archive payload with a fresh random nonce."""
    _key(key)
    if type(scope) is not ArchiveScope or type(payload) is not bytes:
        raise TypeError("exact archive scope and payload bytes required")
    require(len(payload) <= _MAX_BLOB, Code.RESOURCE_LIMIT, "archive blob byte limit")
    nonce = os.urandom(24)
    header = scope.header(len(payload), nonce)
    associated = _DOMAIN + header
    plaintext = _digest(payload) + payload
    ciphertext = ctypes.create_string_buffer(len(plaintext) + 16)
    size = ctypes.c_ulonglong()
    result = _aead().crypto_aead_xchacha20poly1305_ietf_encrypt(
        ciphertext,
        ctypes.byref(size),
        plaintext,
        len(plaintext),
        associated,
        len(associated),
        None,
        nonce,
        key,
    )
    require(
        result == 0 and size.value == ctypes.sizeof(ciphertext),
        Code.INTEGRITY,
        "archive encryption refused",
    )
    return codec.encode([header, ciphertext.raw])


def open_archive_blob(scope: ArchiveScope, key: bytes, envelope: bytes) -> bytes:
    """Authenticate the caller's exact account, repository, epoch and blob kind."""
    _key(key)
    if type(scope) is not ArchiveScope:
        raise TypeError("exact archive scope required")
    wire = codec.decode(envelope, max_bytes=_MAX_BLOB + 512, max_items=3, max_depth=2)
    if type(wire) is not list or len(wire) != 2:
        raise ContentError(Code.INVALID_ENCODING, "invalid archive envelope")
    header, ciphertext = wire
    if type(header) is not bytes or type(ciphertext) is not bytes:
        raise ContentError(Code.INVALID_ENCODING, "invalid archive envelope fields")
    fields = codec.decode(header, max_bytes=256, max_items=8, max_depth=2)
    if type(fields) is not list or len(fields) != 7:
        raise ContentError(Code.INVALID_ENCODING, "invalid archive header")
    payload_size, nonce = fields[5:]
    if (
        type(payload_size) is not int
        or not 0 <= payload_size <= _MAX_BLOB
        or type(nonce) is not bytes
        or len(nonce) != 24
        or len(ciphertext) != payload_size + 48
        or header != scope.header(payload_size, nonce)
    ):
        raise ContentError(Code.INTEGRITY, "archive scope or lengths differ")
    plaintext = ctypes.create_string_buffer(payload_size + 32)
    size = ctypes.c_ulonglong()
    associated = _DOMAIN + header
    result = _aead().crypto_aead_xchacha20poly1305_ietf_decrypt(
        plaintext,
        ctypes.byref(size),
        None,
        ciphertext,
        len(ciphertext),
        associated,
        len(associated),
        nonce,
        key,
    )
    require(
        result == 0 and size.value == ctypes.sizeof(plaintext),
        Code.INTEGRITY,
        "archive authentication failed",
    )
    digest, data = plaintext.raw[:32], plaintext.raw[32:]
    require(
        digest == _digest(data), Code.INTEGRITY, "archive plaintext identity differs"
    )
    return data
