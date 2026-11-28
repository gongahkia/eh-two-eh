"""Exact review cut committed by an acceptance signature."""

import hashlib
from dataclasses import dataclass
from typing import Self

from . import codec, content
from .errors import Code, ContentError, require
from .identities import RecordId

MAX_PROOF = 4 * 1024 * 1024
_DOMAIN = b"yeokcham/reference/acceptance-review-cut/v2\0"


@dataclass(frozen=True)
class ReviewProof:
    policy: RecordId
    # decision identity, the policy that authorized it, statement, signature
    decisions: tuple[tuple[RecordId, RecordId, bytes, bytes], ...]

    def encode(self) -> bytes:
        identities = tuple(row[0].raw for row in self.decisions)
        require(
            len(identities) <= 8192 and identities == tuple(sorted(set(identities))),
            Code.NONCANONICAL,
            "review proof decision order or count",
        )
        require(
            sum(len(wire) + 144 for _, _, wire, _ in self.decisions) <= MAX_PROOF - 128,
            Code.RESOURCE_LIMIT,
            "review proof metadata budget",
        )
        entries: list[codec.Value] = []
        for identity, policy, wire, sig in self.decisions:
            require(
                1 <= len(wire) <= 32768 and len(sig) == 64,
                Code.INVALID_ENCODING,
                "review proof decision size",
            )
            entries.append([identity.raw, policy.raw, wire, sig])
        return codec.encode([2, self.policy.raw, entries])

    @classmethod
    def decode(cls, raw: bytes) -> Self:
        version, policy, entries = content.array(
            codec.decode(raw, max_bytes=MAX_PROOF, max_items=5 * 8192 + 4, max_depth=3),
            3,
        )
        if (
            type(version) is not int
            or version != 2
            or type(entries) is not list
            or len(entries) > 8192
        ):
            raise ContentError(Code.INVALID_ENCODING, "review proof fields")
        decisions = []
        for row in entries:
            identity, authorizing, wire, sig = content.array(row, 4)
            if type(wire) is not bytes or type(sig) is not bytes:
                raise ContentError(
                    Code.INVALID_ENCODING, "review proof statement fields"
                )
            decisions.append(
                (
                    RecordId(content.reference(identity)),
                    RecordId(content.reference(authorizing)),
                    wire,
                    sig,
                )
            )
        proof = cls(RecordId(content.reference(policy)), tuple(decisions))
        require(proof.encode() == raw, Code.NONCANONICAL, "review proof bytes")
        return proof


def review_context(raw: bytes) -> RecordId:
    return RecordId(hashlib.sha256(_DOMAIN + raw).digest())
