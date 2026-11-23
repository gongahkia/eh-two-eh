"""Exact private copy-out locator and the native binding of its sealed stage."""

from dataclasses import dataclass
from typing import Self

from . import codec
from .attachment_control import NativeKey, _array, _bytes, _decode
from .copy_out_plan import CopyOutPlanId
from .errors import Code, require
from .identities import Identity, RepositoryId, SnapshotId

MAX_CLAIM_BYTES = 512
MAX_BINDING_BYTES = 512
_CLAIM_TAG = "yeokcham-destination-claim"


class CopyOutOperationId(Identity):
    size = 16


class CopyOutClaimToken(Identity):
    size = 16


@dataclass(frozen=True)
class CopyOutClaim:
    repository: RepositoryId
    operation: CopyOutOperationId
    plan: CopyOutPlanId
    target: SnapshotId
    token: CopyOutClaimToken

    def __post_init__(self) -> None:
        require(
            type(self.repository) is RepositoryId
            and type(self.operation) is CopyOutOperationId
            and type(self.plan) is CopyOutPlanId
            and type(self.target) is SnapshotId
            and type(self.token) is CopyOutClaimToken,
            Code.INVALID_CONTENT,
            "copy-out claim requires exact operation, Plan, State and token",
        )

    def encode(self) -> bytes:
        return codec.encode(
            [
                _CLAIM_TAG,
                1,
                self.repository.raw,
                self.operation.raw,
                self.plan.raw,
                self.target.raw,
                self.token.raw,
                0,
            ]
        )

    @classmethod
    def decode(cls, raw: bytes) -> Self:
        tag, version, repo, operation, plan, target, token, role = _array(
            _decode(raw, max_bytes=MAX_CLAIM_BYTES, max_items=64, max_depth=8), 8
        )
        require(
            tag == _CLAIM_TAG
            and type(version) is int
            and version == 1
            and type(role) is int
            and role == 0,
            Code.UNSUPPORTED,
            "copy-out claim kind, version or role",
        )
        return cls(
            RepositoryId(_bytes(repo, 32, 32)),
            CopyOutOperationId(_bytes(operation, 16, 16)),
            CopyOutPlanId(_bytes(plan, 32, 32)),
            SnapshotId(_bytes(target, 32, 32)),
            CopyOutClaimToken(_bytes(token, 16, 16)),
        )


@dataclass(frozen=True)
class CopyOutStageBinding:
    staging: NativeKey
    parent: NativeKey
    root: NativeKey
    metadata: NativeKey
    marker: NativeKey

    def __post_init__(self) -> None:
        directories = (self.staging, self.parent, self.root, self.metadata)
        keys = (*directories, self.marker)
        require(
            all(type(key) is NativeKey for key in keys),
            Code.INVALID_CONTENT,
            "copy-out stage requires exact native keys",
        )
        for directory in directories:
            NativeKey.parse(directory.value(), kind=2)
        NativeKey.parse(self.marker.value(), kind=0)
        require(
            len(set(keys)) == len(keys)
            and all(key.scope == self.root.scope for key in keys),
            Code.INVALID_CONTENT,
            "copy-out stage has repeated identities or crosses a mount",
        )

    def encode(self) -> bytes:
        return codec.encode(
            [
                key.value()
                for key in (
                    self.staging,
                    self.parent,
                    self.root,
                    self.metadata,
                    self.marker,
                )
            ]
        )

    @classmethod
    def decode(cls, raw: bytes) -> Self:
        staging, parent, root, metadata, marker = _array(
            _decode(raw, max_bytes=MAX_BINDING_BYTES, max_items=64, max_depth=4), 5
        )
        return cls(
            NativeKey.parse(staging, kind=2),
            NativeKey.parse(parent, kind=2),
            NativeKey.parse(root, kind=2),
            NativeKey.parse(metadata, kind=2),
            NativeKey.parse(marker, kind=0),
        )
