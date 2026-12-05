"""Project portable history across legacy and current workflow tables."""

import sqlite3
from dataclasses import dataclass

from .candidate_reference import BasisKind, VerifiedBasis
from .composition import Path
from .errors import Code, ContentError, require
from .identities import RecordId, RepositoryId, SnapshotId
from .normalization import Result
from .reference_composition import LIMITS
from .reference_history import AcceptedRecord, HistoryControl, HistoryGraph, walk
from .reference_reconcile import HeadChoice


@dataclass(frozen=True)
class PeerStatus:
    current: VerifiedBasis
    heads: tuple[RecordId, ...]
    checkout_basis: VerifiedBasis | None = None


@dataclass(frozen=True)
class ReconciliationPreview:
    status: PeerStatus
    result: Result
    state: SnapshotId | None
    choices: tuple[HeadChoice, ...]
    conflict_lines: tuple[tuple[RecordId, Path, str], ...] = ()


def genesis(db: sqlite3.Connection, repository: RepositoryId) -> VerifiedBasis | None:
    row = db.execute("""
        SELECT b.record,b.snapshot FROM workflow_branch h
          JOIN workflow_basis b ON b.record=h.genesis
    """).fetchone()
    if row is None:
        return None
    return VerifiedBasis(
        repository, BasisKind.ACCEPTED, RecordId(row[0]), SnapshotId(row[1])
    )


def head_set(
    db: sqlite3.Connection, current: RecordId, *, peer: bool
) -> tuple[RecordId, ...]:
    if not peer:
        return (current,)
    rows = db.execute(
        "SELECT record FROM workflow_head ORDER BY record LIMIT ?", (LIMITS.fanout + 1,)
    ).fetchall()
    require(
        1 <= len(rows) <= LIMITS.fanout,
        Code.RESOURCE_LIMIT,
        "known accepted heads budget",
    )
    return tuple(RecordId(row[0]) for row in rows)


def control_at(
    db: sqlite3.Connection,
    identity: RecordId,
    accepted: bool,
    *,
    peer: bool,
    composed: bool,
) -> HistoryControl:
    if accepted:
        row = db.execute(
            "SELECT wire FROM workflow_accepted WHERE result=?", (identity.raw,)
        ).fetchone()
        if row is None and composed:
            row = db.execute(
                "SELECT wire FROM workflow_composed WHERE result=?", (identity.raw,)
            ).fetchone()
        if row is None and peer:
            row = db.execute(
                "SELECT wire FROM workflow_peer_record WHERE record=?", (identity.raw,)
            ).fetchone()
    else:
        row = db.execute(
            "SELECT wire FROM workflow_candidate WHERE record=?", (identity.raw,)
        ).fetchone()
    if row is None:
        raise ContentError(
            Code.UNAVAILABLE, "required accepted history record is missing"
        )
    return HistoryControl(identity, accepted, row[0])


def load_graph(
    db: sqlite3.Connection,
    repository: RepositoryId,
    heads: tuple[RecordId, ...],
    *,
    peer: bool,
    composed: bool,
    incremental: bool = False,
    reviewed: bool = False,
    selected: tuple[RecordId, ...] = (),
) -> HistoryGraph:
    root = genesis(db, repository)
    if root is None:
        raise ContentError(Code.UNAVAILABLE, "no accepted history genesis")

    def lookup(identity: RecordId, accepted: bool) -> HistoryControl:
        return control_at(db, identity, accepted, peer=peer, composed=composed)

    graph = HistoryGraph(
        root,
        walk(
            root,
            heads,
            lookup,
            incremental=incremental,
            reviewed=reviewed,
            selected=selected,
        ),
    )
    require(
        graph.heads == heads, Code.INTEGRITY, "stored accepted head projection differs"
    )
    for identity, state in graph.accepted.items():
        row = db.execute(
            "SELECT snapshot FROM workflow_basis WHERE record=?", (identity.raw,)
        ).fetchone()
        require(
            row == (state.raw,),
            Code.INTEGRITY,
            "stored accepted State projection differs",
        )
    if peer:
        for row_control, parsed in graph.records:
            if isinstance(parsed, AcceptedRecord):
                rows = db.execute(
                    "SELECT parent FROM workflow_parent WHERE record=? ORDER BY parent",
                    (row_control.identity.raw,),
                ).fetchall()
                require(
                    rows == [(parent.raw,) for parent in parsed.parents],
                    Code.INTEGRITY,
                    "stored accepted parent projection differs",
                )
    return graph


def install_record(
    db: sqlite3.Connection,
    row: HistoryControl,
    record: AcceptedRecord,
) -> None:
    prior = db.execute(
        "SELECT snapshot FROM workflow_basis WHERE record=?", (row.identity.raw,)
    ).fetchone()
    if prior is not None:
        check = control_at(db, row.identity, True, peer=True, composed=True)
        parents = db.execute(
            "SELECT parent FROM workflow_parent WHERE record=? ORDER BY parent",
            (row.identity.raw,),
        ).fetchall()
        require(
            prior == (record.state.raw,)
            and check == row
            and parents == [(parent.raw,) for parent in record.parents],
            Code.INTEGRITY,
            "existing accepted record differs",
        )
        return
    db.execute(
        "INSERT INTO workflow_basis VALUES(?,?)", (row.identity.raw, record.state.raw)
    )
    db.execute(
        "INSERT INTO workflow_peer_record VALUES(?,?,?)",
        (row.identity.raw, row.wire, len(record.parents)),
    )
    db.executemany(
        "INSERT INTO workflow_peer_parent VALUES(?,?)",
        [(row.identity.raw, parent.raw) for parent in record.parents],
    )
