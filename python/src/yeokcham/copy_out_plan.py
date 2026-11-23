"""Canonical intent for an exact Save and a qualified absent destination."""

import hashlib
from dataclasses import dataclass
from typing import Self

from . import codec
from .attachment_control import (
    AttachmentBinding,
    AttachmentClaimId,
    AttachmentSealId,
    NativeKey,
    _array,
    _bytes,
    _component,
    _decode,
)
from .errors import Code, require
from .identities import CaptureId, Identity, RepositoryId, SnapshotId, WorkspaceId

MAX_PLAN_BYTES = 18432
_DOMAIN = b"yeokcham/copy-out-plan/v1\0"
_TAG = "yeokcham-copy-out-plan"
_VERSION = 1


class CopyOutPlanId(Identity):
    """Identity of the exact copy-out planning inputs."""


def _sequence(value: object) -> int:
    require(
        type(value) is int and 0 <= value < 2**63 - 1,
        Code.INVALID_CONTENT,
        "invalid copy-out Save sequence",
    )
    assert type(value) is int
    return value


@dataclass(frozen=True)
class CopyOutPlan:
    repository: RepositoryId
    target: CaptureId
    target_state: SnapshotId
    parent: AttachmentBinding
    leaf: bytes
    store_root: NativeKey
    source_attachment: tuple[AttachmentClaimId, AttachmentSealId] | None = None

    def __post_init__(self) -> None:
        require(
            type(self.repository) is RepositoryId
            and type(self.target) is CaptureId
            and type(self.target_state) is SnapshotId
            and type(self.parent) is AttachmentBinding
            and type(self.store_root) is NativeKey,
            Code.INVALID_CONTENT,
            "copy-out Plan requires exact Save, State and native binding",
        )
        _sequence(self.target.sequence)
        _component(self.leaf, first=True)
        parent = AttachmentBinding.parse(self.parent.value())
        root = NativeKey.parse(self.store_root.value(), kind=2)
        require(
            root.scope == parent.keys[0].scope and root not in parent.keys,
            Code.INVALID_CONTENT,
            "copy-out destination and private store overlap or use different mounts",
        )
        require(
            len(parent.components) < 64 and len(self.destination) <= 4095,
            Code.RESOURCE_LIMIT,
            "copy-out destination exceeds the native path bound",
        )
        source = self.source_attachment
        require(
            source is None
            or (
                type(source) is tuple
                and len(source) == 2
                and type(source[0]) is AttachmentClaimId
                and type(source[1]) is AttachmentSealId
            ),
            Code.INVALID_CONTENT,
            "copy-out source requires an exact attachment claim and seal",
        )

    @property
    def destination(self) -> bytes:
        return b"/home/" + b"/".join((*self.parent.components, self.leaf))

    @property
    def identity(self) -> CopyOutPlanId:
        return CopyOutPlanId(hashlib.sha256(_DOMAIN + self.encode()).digest())

    def encode(self) -> bytes:
        return codec.encode(
            [
                _TAG,
                _VERSION,
                self.repository.raw,
                self.target.workspace.raw,
                self.target.sequence,
                self.target_state.raw,
                self.parent.value(),
                self.leaf,
                self.store_root.value(),
                None
                if self.source_attachment is None
                else [identity.raw for identity in self.source_attachment],
            ]
        )

    @classmethod
    def decode(cls, raw: bytes) -> Self:
        tag, version, repo, space, sequence, state, parent, leaf, store, source = (
            _array(
                _decode(raw, max_bytes=MAX_PLAN_BYTES, max_items=1120, max_depth=8), 10
            )
        )
        require(
            tag == _TAG and type(version) is int and version == _VERSION,
            Code.UNSUPPORTED,
            "copy-out Plan kind or version",
        )
        attachment = None
        if source is not None:
            claim, seal = _array(source, 2)
            attachment = (
                AttachmentClaimId(_bytes(claim, 32, 32)),
                AttachmentSealId(_bytes(seal, 32, 32)),
            )
        return cls(
            RepositoryId(_bytes(repo, 32, 32)),
            CaptureId(WorkspaceId(_bytes(space, 16, 16)), _sequence(sequence)),
            SnapshotId(_bytes(state, 32, 32)),
            AttachmentBinding.parse(parent),
            _component(leaf, first=True),
            NativeKey.parse(store, kind=2),
            attachment,
        )
