"""Typed immutable-object roots for the admitted reclamation profiles."""

import sqlite3

from . import (
    archive_workflow_schema,
    detached_schema,
    governed_workflow_schema,
    rebound_restore_schema,
)
from .errors import Code, require
from .identities import ContentId, SnapshotId

_LIMIT = 262144
_ARCHIVE_PROFILES = frozenset(
    (archive_workflow_schema.PROFILE, governed_workflow_schema.PROFILE)
)
RECLAMATION_PROFILES = (
    frozenset((detached_schema.PROFILE, rebound_restore_schema.PROFILE))
    | _ARCHIVE_PROFILES
)
RESTORE_STATE_ROLES = frozenset(
    {
        "baseline",
        "target",
        "working",
        "pair-state",
        "retained",
        "recovery-live",
        "recovery-stage",
        "safety-stage",
    }
)
_EVIDENCE = frozenset(
    {
        "pair-observation",
        "materialized-observation",
        "recovery-observation",
        "recovery-stage-evidence",
        "keep-current-observation",
        "keep-done-evidence",
        "safety-stage-evidence",
        "safety-done-numbered-evidence",
        "safety-done-earlier-evidence",
    }
)


def retained_roots(
    db: sqlite3.Connection, profile: str
) -> tuple[SnapshotId | ContentId, ...]:
    require(
        profile in RECLAMATION_PROFILES, Code.UNSUPPORTED, "unqualified root inventory"
    )
    query = "SELECT 'working' AS role,snapshot AS root FROM root"
    if profile != detached_schema.PROFILE:
        query += """
            UNION SELECT 'working',state FROM attachment_claim
            UNION SELECT 'target',root FROM copy_out_root_pin
            UNION SELECT role,root FROM restore_operation_root
        """
    if profile in _ARCHIVE_PROFILES:
        query += """
            UNION SELECT 'working',snapshot FROM save
            UNION SELECT 'target',snapshot FROM workflow_basis
            UNION SELECT 'target',snapshot FROM workflow_candidate
            UNION SELECT 'target',snapshot FROM workflow_outbox
            UNION SELECT 'working',snapshot FROM archive_save_pin
            UNION SELECT 'archive-image',image FROM archive_request
        """
    rows = db.execute(query + " LIMIT ?", (_LIMIT + 1,)).fetchall()
    require(len(rows) <= _LIMIT, Code.RESOURCE_LIMIT, "retained root limit")
    result: dict[SnapshotId | ContentId, None] = {}
    for role, raw in rows:
        if role in RESTORE_STATE_ROLES:
            result[SnapshotId(raw)] = None
        else:
            require(
                role in _EVIDENCE or role == "archive-image",
                Code.INTEGRITY,
                "unknown retained root role",
            )
            result[ContentId(raw)] = None
    return tuple(result)
