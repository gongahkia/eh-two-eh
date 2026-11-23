"""Bind review facts to a pinned reference roster and exact signed decisions."""

import hashlib
from dataclasses import dataclass

from . import codec
from .authority_bundle import AuthorityCheckpoint, EpochId, verify_authority_extension
from .errors import Code, require
from .identities import Identity, RecordId, RepositoryId
from .review_policy import DecisionKind, PrincipalId, ReviewDecision, ReviewSubject
from .signing_provider import verify_ed25519

_ROSTER = b"yeokcham/reference/review-roster/v2\0"
_DECISION = b"yeokcham/reference/review-decision/v2\0"


@dataclass(frozen=True)
class ReviewRoster:
    repository: RepositoryId
    epoch: EpochId
    devices: tuple[tuple[bytes, PrincipalId], ...]

    def signing_bytes(self) -> bytes:
        require(
            type(self.repository) is RepositoryId
            and type(self.epoch) is EpochId
            and type(self.devices) is tuple
            and 1 <= len(self.devices) <= 256,
            Code.INVALID_CONTENT,
            "invalid review roster scope",
        )
        previous = b""
        for key, principal in self.devices:
            require(
                type(key) is bytes
                and len(key) == 32
                and previous < key
                and type(principal) is PrincipalId,
                Code.INVALID_CONTENT,
                "roster devices must have one principal and canonical order",
            )
            previous = key
        return _ROSTER + codec.encode(
            [
                2,
                self.repository.raw,
                self.epoch.raw,
                [[key, principal.raw] for key, principal in self.devices],
            ]
        )

    @property
    def identity(self) -> RecordId:
        return RecordId(hashlib.sha256(self.signing_bytes()).digest())


def verify_review_roster(
    roster: ReviewRoster,
    signature: bytes,
    *,
    checkpoint: AuthorityCheckpoint,
    epochs: tuple[bytes, ...],
    expected: RecordId,
) -> ReviewRoster:
    authority = verify_authority_extension(checkpoint, epochs)
    require(
        roster.repository == authority.repository
        and authority.heads == (roster.epoch,)
        and roster.identity == expected,
        Code.INTEGRITY,
        "review roster differs from the pinned current roster",
    )
    verify_ed25519(authority.trusted_root, roster.signing_bytes(), signature)
    return roster


@dataclass(frozen=True)
class ReviewStatement:
    roster: RecordId
    device: bytes
    subject: ReviewSubject
    kind: DecisionKind
    serial: int
    parents: tuple[RecordId, ...]
    clears: RecordId | None = None

    def signing_bytes(self) -> bytes:
        subject = self.subject
        require(
            type(self.roster) is RecordId
            and type(self.device) is bytes
            and len(self.device) == 32
            and type(subject) is ReviewSubject
            and type(subject.request) is RecordId
            and type(subject.version) is RecordId
            and isinstance(subject.context, Identity)
            and len(subject.context.raw) == 32
            and type(subject.authors) is frozenset
            and len(subject.authors) <= 256
            and all(type(author) is PrincipalId for author in subject.authors)
            and type(self.kind) is DecisionKind
            and type(self.serial) is int
            and 0 <= self.serial < 2**63
            and type(self.parents) is tuple
            and len(self.parents) <= 128
            and all(type(parent) is RecordId for parent in self.parents)
            and tuple(sorted(set(self.parents), key=lambda parent: parent.raw))
            == self.parents
            and (
                type(self.clears) is RecordId and self.clears in self.parents
                if self.kind is DecisionKind.CLEAR
                else self.clears is None
            ),
            Code.INVALID_CONTENT,
            "invalid exact review statement",
        )
        authors: list[codec.Value] = [
            author.raw
            for author in sorted(subject.authors, key=lambda author: author.raw)
        ]
        return _DECISION + codec.encode(
            [
                2,
                self.roster.raw,
                self.device,
                subject.request.raw,
                subject.version.raw,
                subject.context.raw,
                authors,
                self.kind.value,
                self.serial,
                [parent.raw for parent in self.parents],
                None if self.clears is None else self.clears.raw,
            ]
        )


def verify_review_statement(
    statement: ReviewStatement,
    signature: bytes,
    *,
    verified_roster: ReviewRoster,
    expected: ReviewSubject,
) -> ReviewDecision:
    message = statement.signing_bytes()
    require(
        statement.roster == verified_roster.identity and statement.subject == expected,
        Code.INTEGRITY,
        "review statement differs from the exact roster or subject",
    )
    members = dict(verified_roster.devices)
    require(statement.device in members, Code.UNAVAILABLE, "review device is unlisted")
    verify_ed25519(statement.device, message, signature)
    return ReviewDecision(
        RecordId(hashlib.sha256(message + signature).digest()),
        expected,
        members[statement.device],
        statement.serial,
        statement.parents,
        statement.kind,
        statement.clears,
    )
