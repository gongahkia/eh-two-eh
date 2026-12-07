"""Copyable exact Save references and the durable starting point of a local fork."""

import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING, Self

from .errors import Code, ContentError
from .identities import CaptureId, RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError

if TYPE_CHECKING:
    from .copy_out_recovery_store import CopyOutRecoveryReader
    from .detached_store import DetachedStore

_FORK_KEY = b"yeokcham/checkout-save/v1\0"


@dataclass(frozen=True)
class SaveReference:
    repository: RepositoryId
    capture: CaptureId
    state: SnapshotId

    def __str__(self) -> str:
        return ":".join(
            (
                "yc2",
                self.repository.hex(),
                self.capture.workspace.hex(),
                str(self.capture.sequence),
                self.state.hex(),
            )
        )

    @classmethod
    def parse(cls, value: str) -> Self:
        prefix, repository, space, sequence, state = value.split(":")
        if (
            prefix != "yc2"
            or not sequence.isascii()
            or not sequence.isdecimal()
            or len(sequence) > 19
        ):
            raise ValueError("expected a complete yc2 Save reference")
        return cls(
            RepositoryId.from_hex(repository),
            CaptureId(WorkspaceId.from_hex(space), int(sequence)),
            SnapshotId.from_hex(state),
        )

    def fork_key(self) -> bytes:
        return (
            _FORK_KEY
            + self.capture.workspace.raw
            + self.capture.sequence.to_bytes(8, "big")
            + self.state.raw
        )


def _fork_base(repository: RepositoryId, key: bytes) -> SaveReference | None:
    if not key.startswith(_FORK_KEY) or len(key) != len(_FORK_KEY) + 56:
        return None
    raw = key[len(_FORK_KEY) :]
    return SaveReference(
        repository,
        CaptureId(WorkspaceId(raw[:16]), int.from_bytes(raw[16:24], "big")),
        SnapshotId(raw[24:]),
    )


def fork_origin(
    metadata: "DetachedStore", db: sqlite3.Connection, space: WorkspaceId
) -> SaveReference | None:
    row = db.execute(
        "SELECT key FROM save_request WHERE space=? AND result_seq=0 AND changed=1",
        (space.raw,),
    ).fetchone()
    base = None if row is None else _fork_base(metadata.repository, row[0])
    if base is not None:
        initial = metadata._capture(db, CaptureId(space, 0))
        source = metadata._capture(db, base.capture)
        if initial.snapshot != base.state or source.snapshot != base.state:
            raise StoreError(
                "InvalidStore", "fork starting point differs from its exact Save"
            )
    return base


def references(
    reader: "CopyOutRecoveryReader", capture: CaptureId
) -> tuple[SaveReference, SaveReference | None]:
    metadata = reader._metadata
    with metadata._reader(), metadata._connection() as db:
        db.execute("BEGIN")
        return _references(metadata, db, capture)


def _references(
    metadata: "DetachedStore", db: sqlite3.Connection, capture: CaptureId
) -> tuple[SaveReference, SaveReference | None]:
    repository = metadata.repository
    saved = metadata._capture(db, capture)
    base = fork_origin(metadata, db, capture.workspace)
    if base is None and capture.sequence > 0:
        first = metadata._capture(db, CaptureId(capture.workspace, 0))
        base = SaveReference(repository, first.identity, first.snapshot)
    return SaveReference(repository, capture, saved.snapshot), base


def verify_reference(reader: "CopyOutRecoveryReader", reference: SaveReference) -> None:
    verify_retained_reference(reader._metadata, reference)


def verify_retained_reference(store: "DetachedStore", reference: SaveReference) -> None:
    if store.repository != reference.repository:
        raise StoreError("IdentityMismatch", "Save reference names another repository")
    rows = store.history(
        reference.capture.workspace, after=reference.capture.sequence - 1, limit=1
    )
    if not rows or rows[0].identity != reference.capture:
        raise ContentError(Code.UNAVAILABLE, "exact Save is absent from this Store")
    if rows[0].snapshot != reference.state:
        raise ContentError(Code.INTEGRITY, "reference differs from the retained Save")
