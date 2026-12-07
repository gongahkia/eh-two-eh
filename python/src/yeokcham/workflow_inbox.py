"""List work awaiting a signature or shared review in this Store."""

import os
import sqlite3
from collections.abc import Iterator

from .authority_bundle import Permission
from .candidate_reference import BasisKind, CandidateIntent
from .errors import Code, require
from .identities import RecordId, WorkspaceId
from .publication_reference import PublicationReference, publication_digest
from .reference_history import AcceptedRecord, HistoryControl, parse_control
from .reference_history_db import head_set
from .reference_workflow_store import (
    ReferenceWorkflowReader,
    _authority,
    _read_candidate,
)
from .review_workflow_store import _read_policy
from .ssh_agent_signer import openssh_fingerprint


def _peer_integrations(db: sqlite3.Connection) -> Iterator[tuple[bytes, bytes]]:
    for record, wire in db.execute("SELECT record,wire FROM workflow_peer_record"):
        parsed = parse_control(
            HistoryControl(RecordId(record), True, wire), reviewed=True
        )
        assert isinstance(parsed, AcceptedRecord)
        for item in parsed.selected:
            yield item.raw, record


def known_integrations(
    reader: ReferenceWorkflowReader, selection: tuple[RecordId, ...]
) -> dict[str, list[str]]:
    """Find signed acceptances already known to this governed Store."""
    store = reader._metadata
    found: dict[str, set[str]] = {}
    with store._reader(), store._connection() as db:
        db.execute("BEGIN")
        for item in selection:
            rows = db.execute(
                """SELECT result FROM workflow_accepted WHERE candidate=?
                   UNION ALL
                   SELECT result FROM workflow_composed_selection WHERE candidate=?""",
                (item.raw, item.raw),
            )
            for (record,) in rows:
                found.setdefault(item.hex(), set()).add(RecordId(record).hex())
        wanted = {item.raw: item.hex() for item in selection}
        for candidate, record in _peer_integrations(db):
            if candidate in wanted:
                found.setdefault(wanted[candidate], set()).add(RecordId(record).hex())
    return {candidate: sorted(records) for candidate, records in sorted(found.items())}


def pending_revisions(db: sqlite3.Connection, *, after: bytes = b"") -> Iterator[bytes]:
    integrated = {candidate for candidate, _ in _peer_integrations(db)}
    for (record,) in db.execute(
        """
        SELECT c.record FROM workflow_candidate c WHERE c.record > ?
          AND NOT EXISTS(SELECT 1 FROM workflow_accepted a WHERE a.candidate=c.record)
          AND NOT EXISTS(SELECT 1 FROM workflow_composed_selection s WHERE s.candidate=c.record)
         ORDER BY c.record
        """,
        (after,),
    ):
        if record not in integrated:
            yield record


def _details(intent: CandidateIntent) -> dict[str, object]:
    return {
        "paths": len(intent.scope),
        "selected_paths": [os.fsdecode(b"/".join(path)) for path in intent.scope[:3]],
        "author": openssh_fingerprint(intent.author),
    }


def inbox(
    reader: ReferenceWorkflowReader,
    *,
    limit: int,
    after_prepared: PublicationReference | None,
    after_proposal: RecordId | None,
) -> dict[str, object]:
    store = reader._metadata
    require(1 <= limit <= 100, Code.INVALID_CONTENT, "inbox limit must be 1 to 100")
    if after_prepared is not None:
        require(
            after_prepared.repository == store.repository,
            Code.INTEGRITY,
            "publication reference names another repository",
        )
    prepared = []
    proposals: list[dict[str, object]] = []
    with store._reader(), store._connection() as db:
        db.execute("BEGIN")
        local = db.execute("SELECT current FROM workflow_branch").fetchone()
        if local is None:
            return {
                "status": "Inbox",
                "prepared": [],
                "proposals": [],
                "review": "NoTeam",
            }
        current = RecordId(local[0])
        heads = head_set(db, current, peer=True)
        review = (
            "Diverged"
            if len(heads) > 1
            else "Current"
            if heads == (current,)
            else "Behind"
        )
        trust = _authority(db, store.repository)
        require(
            trust is not None, Code.UNAVAILABLE, "repository has no pinned authority"
        )
        assert trust is not None
        policy = _read_policy(db, trust)
        members = dict(policy.roster.devices)
        publishers = {
            grant.public_key
            for epoch in trust.bundle.epochs
            if epoch.identity == policy.roster.epoch
            for grant in epoch.grants
            if grant.permissions & Permission.PUBLISH
        }
        start = (
            (b"", b"")
            if after_prepared is None
            else (after_prepared.space.raw, after_prepared.key)
        )
        for space, key, sequence, wire in db.execute(
            """
            SELECT o.space,o.key,o.seq,o.intent FROM workflow_outbox o
              LEFT JOIN workflow_published p USING(space,key)
             WHERE p.candidate IS NULL AND (o.space,o.key) > (?,?)
             ORDER BY o.space,o.key LIMIT ?
            """,
            (*start, limit + 1),
        ):
            intent = CandidateIntent.parse(wire)
            require(
                intent.repository == store.repository,
                Code.INTEGRITY,
                "publication repository differs",
            )
            reference = PublicationReference(
                store.repository, WorkspaceId(space), key, publication_digest(wire)
            )
            prepared.append(
                {
                    **_details(intent),
                    "reference": str(reference),
                    "save": sequence,
                    "action": "AuthorUnavailable"
                    if intent.author not in publishers
                    else "PrepareAgain"
                    if intent.epoch != policy.roster.epoch
                    else "InspectHandoff",
                }
            )
        for record in pending_revisions(
            db, after=b"" if after_proposal is None else after_proposal.raw
        ):
            if len(proposals) == limit + 1:
                break
            identity = RecordId(record)
            intent = _read_candidate(db, identity).intent
            action = "InspectProposal"
            if intent.author not in members:
                action = "AuthorUnavailable"
            elif review != "Current":
                action = "Reconcile" if review == "Diverged" else "CatchUp"
            elif (
                intent.basis.kind is not BasisKind.ACCEPTED
                or intent.basis.record != current
            ):
                action = "CompareWithCurrent"
            proposals.append(
                {
                    **_details(intent),
                    "record": identity.hex(),
                    "basis": intent.basis.record.hex(),
                    "action": action,
                }
            )
    next_prepared = prepared[limit - 1]["reference"] if len(prepared) > limit else None
    next_proposal = proposals[limit - 1]["record"] if len(proposals) > limit else None
    return {
        "status": "Inbox",
        "review": review,
        "prepared": prepared[:limit],
        "proposals": proposals[:limit],
        "next_prepared": next_prepared,
        "next_proposal": next_proposal,
    }
