"""Exact private controls carried by the M2.3B.2 attachment profile."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal

from . import codec
from .errors import Code, ContentError, require
from .identities import Identity, RepositoryId, SnapshotId, WorkspaceId

CLAIM_DOMAIN = b"yeokcham/space-attachment-claim/v1\0"
SEAL_DOMAIN = b"yeokcham/space-attachment-intent/v2\0"
INITIAL_STATE = SnapshotId.from_hex(
    "5127fbdb51ff040f99d783f89654bb1f5b3b532806de2d476ba1c80068d99e55"
)


class AttachmentToken(Identity):
    size = 16


class AttachmentClaimId(Identity):
    pass


class AttachmentSealId(Identity):
    pass


def _array(value: codec.Value, count: int | None = None) -> list[codec.Value]:
    if type(value) is not list or (count is not None and len(value) != count):
        raise ContentError(Code.INVALID_ENCODING, "attachment array shape")
    return value


def _bytes(value: codec.Value, low: int, high: int) -> bytes:
    if type(value) is not bytes or not low <= len(value) <= high:
        raise ContentError(Code.INVALID_CONTENT, "attachment byte field width")
    return value


def _uint32(value: codec.Value) -> int:
    if type(value) is not int or not 0 <= value < 1 << 32:
        raise ContentError(Code.INVALID_CONTENT, "invalid attachment device number")
    return value


def _component(value: codec.Value, *, first: bool) -> bytes:
    name = _bytes(value, 1, 255)
    require(
        name not in (b".", b"..", b".yeokcham", b".yeokcham-v2")
        and (not first or name != b".git")
        and b"/" not in name
        and b"\0" not in name,
        Code.INVALID_CONTENT,
        "reserved or traversing attachment path",
    )
    return name


def _decode(
    raw: bytes, *, max_bytes: int, max_items: int, max_depth: int
) -> codec.Value:
    value = codec.decode(
        raw, max_bytes=max_bytes, max_items=max_items, max_depth=max_depth
    )
    require(codec.encode(value) == raw, Code.NONCANONICAL, "attachment control bytes")
    return value


@dataclass(frozen=True)
class NativeKey:
    boot: bytes
    mount: bytes
    major: int
    minor: int
    kind: Literal[0, 1, 2]
    handle: bytes
    qualifier: Literal[0, 1] = 0

    @property
    def scope(self) -> tuple[bytes, bytes, int, int]:
        return self.boot, self.mount, self.major, self.minor

    def in_scope(self, scope: tuple[bytes, bytes, int, int]) -> NativeKey:
        return NativeKey(*scope, self.kind, self.handle, self.qualifier)

    def value(self) -> list[codec.Value]:
        return [
            self.qualifier,
            self.boot,
            self.mount,
            self.major,
            self.minor,
            self.kind,
            77 if self.qualifier == 0 else 1,
            self.handle,
        ]

    @classmethod
    def parse(cls, value: codec.Value, *, kind: Literal[0, 1, 2]) -> NativeKey:
        qualifier, boot, mount, major, minor, actual_kind, version, handle = _array(
            value, 8
        )
        require(
            type(qualifier) is int
            and type(version) is int
            and (qualifier, version) in ((0, 77), (1, 1)),
            Code.UNSUPPORTED,
            "attachment native qualifier or handle type",
        )
        require(
            type(actual_kind) is int and actual_kind == kind,
            Code.INVALID_CONTENT,
            "attachment native kind",
        )
        return cls(
            _bytes(boot, 16, 16),
            _bytes(mount, 8, 8),
            _uint32(major),
            _uint32(minor),
            kind,
            _bytes(handle, 20, 20) if qualifier == 0 else _bytes(handle, 16, 16),
            0 if qualifier == 0 else 1,
        )


@dataclass(frozen=True)
class AttachmentBinding:
    components: tuple[bytes, ...]
    keys: tuple[NativeKey, ...]

    def value(self) -> list[codec.Value]:
        return [list(self.components), [key.value() for key in self.keys]]

    @classmethod
    def parse(cls, value: codec.Value) -> AttachmentBinding:
        names, ancestors = _array(value, 2)
        names = _array(names)
        require(1 <= len(names) <= 64, Code.RESOURCE_LIMIT, "attachment path depth")
        parts = tuple(_component(name, first=i == 0) for i, name in enumerate(names))
        require(
            5 + sum(len(part) + 1 for part in parts) <= 4095,
            Code.RESOURCE_LIMIT,
            "attachment path bytes",
        )
        keys = tuple(
            NativeKey.parse(item, kind=2) for item in _array(ancestors, len(parts) + 1)
        )
        require(
            all(
                key.scope == keys[0].scope and key.qualifier == keys[0].qualifier
                for key in keys
            )
            and len(set(keys)) == len(keys),
            Code.INVALID_CONTENT,
            "mixed or repeated attachment ancestry",
        )
        raw = codec.encode(value)
        _decode(raw, max_bytes=16384, max_items=1024, max_depth=8)
        return cls(parts, keys)


@dataclass(frozen=True)
class AttachmentClaim:
    identity: AttachmentClaimId
    repository: RepositoryId
    workspace: WorkspaceId
    token: AttachmentToken
    request: bytes
    parent: AttachmentBinding
    leaf: bytes
    staging: AttachmentBinding
    initial_state: SnapshotId
    wire: bytes
    seeded: bool = False
    adopted: NativeKey | None = None
    adoption_volume: tuple[bytes, bytes] | None = None

    @classmethod
    def from_projection(
        cls,
        raw: bytes,
        *,
        identity: bytes,
        repository: RepositoryId,
        workspace: WorkspaceId,
        token: bytes,
        request: bytes,
        parent: bytes,
        leaf: bytes,
        staging: bytes,
        state: bytes,
        seeded: bool = False,
        adoption: bool = False,
    ) -> AttachmentClaim:
        value = _decode(raw, max_bytes=32768, max_items=2060, max_depth=8)
        fields = _array(value)
        if len(fields) not in (10, 11, 12):
            raise ContentError(Code.INVALID_ENCODING, "attachment claim field count")
        tag, version, repo, space, nonce, key, dest, name, stage, initial = fields[:10]
        require(
            type(tag) is int
            and tag == 12
            and type(version) is int
            and (
                (len(fields) == 10 and (version == 1 or (seeded and version == 2)))
                or (len(fields) == 11 and adoption and version == 3)
                or (len(fields) == 12 and adoption and version == 4)
            ),
            Code.UNSUPPORTED,
            "attachment claim version",
        )
        claim_id = AttachmentClaimId(hashlib.sha256(CLAIM_DOMAIN + raw).digest())
        require(
            _bytes(repo, 32, 32) == repository.raw
            and _bytes(space, 16, 16) == workspace.raw
            and _bytes(nonce, 16, 16) == token
            and _bytes(key, 1, 128) == request
            and _component(name, first=True) == leaf
            and _bytes(initial, 32, 32) == state
            and (version != 1 or state == INITIAL_STATE.raw)
            and codec.encode(dest) == parent
            and codec.encode(stage) == staging
            and claim_id.raw == identity,
            Code.INVALID_CONTENT,
            "attachment claim projection mismatch",
        )
        direct, staging_parent = (
            AttachmentBinding.parse(dest),
            AttachmentBinding.parse(stage),
        )
        adopted = NativeKey.parse(fields[10], kind=2) if version in (3, 4) else None
        adoption_volume = None
        if version == 4:
            fsid, subvolume = _array(fields[11], 2)
            adoption_volume = (_bytes(fsid, 16, 16), _bytes(subvolume, 16, 16))
            require(
                bytes(16) not in adoption_volume,
                Code.INVALID_CONTENT,
                "empty stable adoption volume",
            )
        require(
            direct.keys[0] == staging_parent.keys[0]
            and direct.keys[-1] not in staging_parent.keys
            and staging_parent.keys[-1] not in direct.keys
            and (
                adopted is None
                or (
                    adopted.scope == direct.keys[0].scope
                    and adopted.qualifier == direct.keys[0].qualifier
                    and adopted not in direct.keys + staging_parent.keys
                )
            ),
            Code.INVALID_CONTENT,
            "overlapping or different-mount attachment parents",
        )
        return cls(
            claim_id,
            repository,
            workspace,
            AttachmentToken(token),
            request,
            direct,
            leaf,
            staging_parent,
            SnapshotId(state),
            raw,
            version == 2,
            adopted,
            adoption_volume,
        )


@dataclass(frozen=True)
class AttachmentSeal:
    identity: AttachmentSealId
    root: NativeKey
    metadata: NativeKey
    marker_key: NativeKey
    marker: bytes

    @classmethod
    def from_projection(
        cls,
        claim: AttachmentClaim,
        identity: bytes,
        root: bytes,
        metadata: bytes,
        marker_key: bytes,
        marker: bytes,
    ) -> AttachmentSeal:
        root_value = _decode(root, max_bytes=256, max_items=9, max_depth=2)
        root_native = NativeKey.parse(root_value, kind=2)
        meta_native = NativeKey.parse(
            _decode(metadata, max_bytes=256, max_items=9, max_depth=2), kind=2
        )
        mark_native = NativeKey.parse(
            _decode(marker_key, max_bytes=256, max_items=9, max_depth=2), kind=0
        )
        wire = codec.encode([11, 2, claim.identity.raw, root_value])
        seal_id = AttachmentSealId(hashlib.sha256(SEAL_DOMAIN + wire).digest())
        expected = codec.encode(
            [
                10,
                2,
                claim.repository.raw,
                claim.workspace.raw,
                claim.token.raw,
                seal_id.raw,
            ]
        )
        parents = claim.parent.keys + claim.staging.keys
        require(
            identity == seal_id.raw
            and marker == expected
            and root_native.scope
            == meta_native.scope
            == mark_native.scope
            == parents[0].scope
            and root_native.qualifier
            == meta_native.qualifier
            == mark_native.qualifier
            == parents[0].qualifier
            and root_native not in parents
            and (claim.adopted is None or root_native == claim.adopted)
            and meta_native not in parents
            and root_native != meta_native,
            Code.INVALID_CONTENT,
            "attachment seal or marker projection mismatch",
        )
        return cls(seal_id, root_native, meta_native, mark_native, marker)
