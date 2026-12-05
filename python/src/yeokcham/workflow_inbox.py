"""List work awaiting a signature or shared review in this Store."""

import sqlite3

from .candidate_reference import CandidateIntent
from .errors import Code, require
from .identities import RecordId, WorkspaceId
from .publication_reference import PublicationReference, publication_digest
from .reference_history import AcceptedRecord, HistoryControl, parse_control
from .reference_history_db import head_set
from .reference_workflow_store import ReferenceWorkflowReader, _read_candidate
from .ssh_agent_signer import openssh_fingerprint


def _peer_selections(db: sqlite3.Connection) -> set[bytes]:
    selected: set[bytes] = set()
    for record, wire in db.execute("SELECT record,wire FROM workflow_peer_record"):
        parsed = parse_control(
            HistoryControl(RecordId(record), True, wire), reviewed=True
        )
        assert isinstance(parsed, AcceptedRecord)
        selected.update(item.raw for item in parsed.selected)
    return selected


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
                    "reference": str(reference),
                    "save": sequence,
                    "paths": len(intent.scope),
                    "author": openssh_fingerprint(intent.author),
                }
            )
        peer_selected = _peer_selections(db)
        for (record,) in db.execute(
            """
            SELECT c.record FROM workflow_candidate c WHERE c.record > ?
              AND NOT EXISTS(SELECT 1 FROM workflow_accepted a WHERE a.candidate=c.record)
              AND NOT EXISTS(SELECT 1 FROM workflow_composed_selection s WHERE s.candidate=c.record)
             ORDER BY c.record
            """,
            (b"" if after_proposal is None else after_proposal.raw,),
        ):
            if record in peer_selected:
                continue
            if len(proposals) == limit + 1:
                break
            identity = RecordId(record)
            intent = _read_candidate(db, identity).intent
            proposals.append(
                {
                    "record": identity.hex(),
                    "basis": intent.basis.record.hex(),
                    "paths": len(intent.scope),
                    "author": openssh_fingerprint(intent.author),
                }
            )
    next_prepared = prepared[limit - 1]["reference"] if len(prepared) > limit else None
    next_proposal = proposals[limit - 1]["record"] if len(proposals) > limit else None
    return {
        "status": "Inbox",
        "review": "Diverged"
        if len(heads) > 1
        else "Current"
        if heads == (current,)
        else "Behind",
        "prepared": prepared[:limit],
        "proposals": proposals[:limit],
        "next_prepared": next_prepared,
        "next_proposal": next_proposal,
    }
