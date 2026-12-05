"""Bounded reference authority proof for the selected V2 signing path."""

import hashlib
from dataclasses import dataclass
from enum import IntEnum

from . import codec
from .errors import Code, ContentError, require
from .identities import Identity, RepositoryId
from .signing_provider import ExternalEd25519Signer, verify_ed25519

_SIGNING_DOMAIN = b"yeokcham/authority/epoch/v2\0"
_IDENTITY_DOMAIN = b"yeokcham/authority/epoch-id/v2\0"
_EPOCHS = 128
_GRANTS = 256


class EpochId(Identity):
    pass


class Permission(IntEnum):
    PUBLISH = 1
    ACCEPT = 2
    BRANCH = 4


@dataclass(frozen=True)
class Grant:
    public_key: bytes
    permissions: int


@dataclass(frozen=True)
class AuthorityEpoch:
    identity: EpochId
    parent: EpochId | None
    serial: int
    grants: tuple[Grant, ...]

    def _key(self, public_key: bytes, permission: Permission) -> bytes:
        if type(permission) is not Permission:
            raise TypeError("expected a typed authority permission")
        for grant in self.grants:
            if grant.public_key == public_key and grant.permissions & permission:
                return grant.public_key
        raise ContentError(Code.UNAVAILABLE, "author has no exact authority grant")


@dataclass(frozen=True)
class AuthorityCheckpoint:
    """Repository trust and heads retained from a locally verified bundle."""

    repository: RepositoryId
    trusted_root: bytes
    heads: tuple[EpochId, ...]

    def __post_init__(self) -> None:
        if (
            type(self.repository) is not RepositoryId
            or type(self.trusted_root) is not bytes
            or len(self.trusted_root) != 32
            or type(self.heads) is not tuple
            or not 1 <= len(self.heads) <= _EPOCHS
            or any(type(head) is not EpochId for head in self.heads)
            or any(
                left.raw >= right.raw for left, right in zip(self.heads, self.heads[1:])
            )
        ):
            raise ValueError("invalid local authority checkpoint")


@dataclass(frozen=True)
class AuthorityBundle:
    repository: RepositoryId
    trusted_root: bytes
    epochs: tuple[AuthorityEpoch, ...]
    heads: tuple[EpochId, ...]

    @property
    def checkpoint(self) -> AuthorityCheckpoint:
        return AuthorityCheckpoint(self.repository, self.trusted_root, self.heads)

    def historical_key(
        self, epoch: EpochId, public_key: bytes, permission: Permission
    ) -> bytes:
        for recorded in self.epochs:
            if recorded.identity == epoch:
                return recorded._key(public_key, permission)
        raise ContentError(Code.UNAVAILABLE, "missing exact authority epoch")

    def admission_key(
        self, expected: EpochId, public_key: bytes, permission: Permission
    ) -> bytes:
        require(
            len(self.heads) == 1, Code.UNAVAILABLE, "authority fork needs resolution"
        )
        require(
            self.heads == (expected,),
            Code.UNAVAILABLE,
            "current authority head changed",
        )
        return self.historical_key(expected, public_key, permission)


def _bytes(value: codec.Value, width: int) -> bytes:
    if type(value) is not bytes or len(value) != width:
        raise ContentError(Code.INVALID_CONTENT, "invalid authority byte field")
    return value


def _decode_epoch(
    repository: RepositoryId, root_key: bytes, wire: bytes
) -> AuthorityEpoch:
    envelope = codec.decode(wire, max_bytes=16384, max_items=3, max_depth=2)
    if (
        type(envelope) is not list
        or len(envelope) != 2
        or type(envelope[0]) is not bytes
    ):
        raise ContentError(Code.INVALID_ENCODING, "invalid authority envelope")
    body, signature = envelope
    assert isinstance(body, bytes)
    signature = _bytes(signature, 64)
    value = codec.decode(body, max_bytes=16384, max_items=3 * _GRANTS + 12, max_depth=4)
    if type(value) is not dict or tuple(value) != (0, 1, 2, 3, 4):
        raise ContentError(Code.INVALID_ENCODING, "invalid authority epoch fields")
    require(
        type(value[0]) is int and value[0] == 2,
        Code.UNSUPPORTED,
        "authority epoch version",
    )
    require(
        _bytes(value[1], 32) == repository.raw,
        Code.INVALID_CONTENT,
        "authority repository mismatch",
    )
    parent = None if value[2] is None else EpochId(_bytes(value[2], 32))
    serial = value[3]
    raw_grants = value[4]
    if type(serial) is not int or serial < 0 or type(raw_grants) is not list:
        raise ContentError(Code.INVALID_CONTENT, "invalid authority serial or grants")
    require(len(raw_grants) <= _GRANTS, Code.RESOURCE_LIMIT, "authority grant budget")
    grants = []
    previous = b""
    for row in raw_grants:
        if type(row) is not list or len(row) != 2:
            raise ContentError(Code.INVALID_CONTENT, "invalid exact authority grant")
        key, flags = _bytes(row[0], 32), row[1]
        if key <= previous or type(flags) is not int or not 1 <= flags <= 7:
            raise ContentError(
                Code.INVALID_CONTENT, "duplicate, unsorted or unsupported grant"
            )
        grants.append(Grant(key, flags))
        previous = key
    verify_ed25519(root_key, _SIGNING_DOMAIN + body, signature)
    identity = EpochId(hashlib.sha256(_IDENTITY_DOMAIN + wire).digest())
    return AuthorityEpoch(identity, parent, serial, tuple(grants))


def sign_initial_epoch(
    repository: RepositoryId, grants: tuple[Grant, ...], signer: ExternalEd25519Signer
) -> bytes:
    return _sign_epoch(repository, grants, signer, None, 0)


def sign_successor_epoch(
    repository: RepositoryId,
    previous: AuthorityEpoch,
    grants: tuple[Grant, ...],
    signer: ExternalEd25519Signer,
) -> bytes:
    return _sign_epoch(
        repository, grants, signer, previous.identity, previous.serial + 1
    )


def _sign_epoch(
    repository: RepositoryId,
    grants: tuple[Grant, ...],
    signer: ExternalEd25519Signer,
    parent: EpochId | None,
    serial: int,
) -> bytes:
    rows: list[codec.Value] = [
        [grant.public_key, int(grant.permissions)]
        for grant in sorted(grants, key=lambda grant: grant.public_key)
    ]
    body = codec.encode(
        {
            0: 2,
            1: repository.raw,
            2: None if parent is None else parent.raw,
            3: serial,
            4: rows,
        }
    )
    return codec.encode([body, signer.sign_exact(_SIGNING_DOMAIN + body)])


def verify_authority_bundle(
    *,
    repository: RepositoryId,
    trusted_root: bytes,
    records: tuple[bytes, ...],
) -> AuthorityBundle:
    """Verify complete root-signed history against an independently pinned key."""
    if type(repository) is not RepositoryId or type(records) is not tuple:
        raise TypeError("expected an exact repository and authority bundle")
    require(1 <= len(records) <= _EPOCHS, Code.RESOURCE_LIMIT, "authority epoch budget")
    epochs = {}
    for wire in records:
        epoch = _decode_epoch(repository, trusted_root, wire)
        require(
            epoch.identity not in epochs,
            Code.INVALID_CONTENT,
            "duplicate authority epoch",
        )
        epochs[epoch.identity] = epoch
    roots = [epoch for epoch in epochs.values() if epoch.parent is None]
    require(
        len(roots) == 1 and roots[0].serial == 0,
        Code.INVALID_CONTENT,
        "exact authority genesis required",
    )
    heads = set(epochs)
    for epoch in epochs.values():
        if epoch.parent is None:
            continue
        parent = epochs.get(epoch.parent)
        if parent is None:
            raise ContentError(Code.UNAVAILABLE, "missing authority predecessor")
        require(
            epoch.serial == parent.serial + 1,
            Code.INVALID_CONTENT,
            "authority serial discontinuity",
        )
        heads.discard(parent.identity)
    return AuthorityBundle(
        repository,
        trusted_root,
        tuple(
            sorted(epochs.values(), key=lambda item: (item.serial, item.identity.raw))
        ),
        tuple(sorted(heads, key=lambda item: item.raw)),
    )


def verify_authority_extension(
    checkpoint: AuthorityCheckpoint, records: tuple[bytes, ...]
) -> AuthorityBundle:
    """Accept an incoming proof only if it includes every locally known head."""
    if type(checkpoint) is not AuthorityCheckpoint:
        raise TypeError("expected the locally retained authority checkpoint")
    bundle = verify_authority_bundle(
        repository=checkpoint.repository,
        trusted_root=checkpoint.trusted_root,
        records=records,
    )
    observed = {epoch.identity for epoch in bundle.epochs}
    require(
        observed.issuperset(checkpoint.heads),
        Code.UNAVAILABLE,
        "authority proof omits a locally recorded head",
    )
    return bundle
