"""Issue and retain peer receipts against the exact locally verified membership."""

import sqlite3

from . import membership_receipt_schema as schema
from .authority_bundle import AuthorityBundle
from .clone_reference import CloneReference
from .errors import Code, require
from .governed_workflow_store import GovernedWorkflowReader, GovernedWorkflowStore
from .identities import RepositoryId
from .membership_receipt import MembershipReceipt
from .reference_workflow_store import _authority, _Trust
from .review_workflow_store import RequiredReview, _read_policy
from .signing_provider import ExternalEd25519Signer, verify_ed25519


def _member(peer: bytes, policy: RequiredReview, authority: AuthorityBundle) -> None:
    epoch = next(
        (entry for entry in authority.epochs if entry.identity == policy.roster.epoch),
        None,
    )
    require(
        epoch is not None
        and any(grant.public_key == peer for grant in epoch.grants)
        and peer in dict(policy.roster.devices),
        Code.UNAVAILABLE,
        "receipt signer is outside the exact membership roster and authority grants",
    )


def _membership(
    db: sqlite3.Connection, repository: RepositoryId
) -> tuple[_Trust, RequiredReview]:
    trust = _authority(db, repository)
    require(
        trust is not None, Code.UNAVAILABLE, "receive a trusted team invitation first"
    )
    assert trust is not None
    return trust, _read_policy(db, trust)


def acknowledge(
    reader: GovernedWorkflowReader,
    pins: CloneReference,
    signer: ExternalEd25519Signer,
) -> MembershipReceipt:
    store = reader._metadata
    with store._reader(), store._connection() as db:
        trust, policy = _membership(db, store.repository)
        authority = trust.bundle
        require(
            (pins.repository, pins.root)
            == (authority.repository, authority.trusted_root),
            Code.INTEGRITY,
            "membership trust reference differs from the verified repository or root",
        )
        require(
            (pins.epoch, pins.policy) == (policy.roster.epoch, policy.identity)
            and db.execute(
                "SELECT 1 FROM workflow_basis WHERE record=?", (pins.record.raw,)
            ).fetchone()
            is not None,
            Code.UNAVAILABLE,
            "receive the exact invitation before acknowledging its current membership",
        )
        _member(signer.public_key, policy, authority)
    return MembershipReceipt.sign(
        pins.repository, pins.root, pins.epoch, pins.policy, signer
    )


def _verify_receipt(
    receipt: MembershipReceipt, policy: RequiredReview, authority: AuthorityBundle
) -> None:
    require(
        receipt.repository == policy.roster.repository == authority.repository
        and (receipt.root, receipt.epoch, receipt.policy)
        == (authority.trusted_root, policy.roster.epoch, policy.identity),
        Code.INTEGRITY,
        "membership receipt differs from the verified repository, root, epoch or policy",
    )
    _member(receipt.peer, policy, authority)
    receipt.verify_signature()


def record_receipt(
    writer: GovernedWorkflowStore, raw: bytes
) -> tuple[MembershipReceipt, bool, bool]:
    receipt = MembershipReceipt.parse(raw)
    store = writer._metadata
    with store._reader(), store._transaction("team-membership-receipt") as db:
        trust, current = _membership(db, store.repository)
        policy = current
        is_current = receipt.policy == current.identity
        if not is_current:
            row = db.execute(
                "SELECT wire,signature FROM workflow_policy WHERE id=?",
                (receipt.policy.raw,),
            ).fetchone()
            require(
                row is not None,
                Code.UNAVAILABLE,
                "receipt policy is unavailable in this Store",
            )
            assert row is not None
            policy = RequiredReview.parse(row[0])
            require(
                policy.identity == receipt.policy,
                Code.INTEGRITY,
                "historical receipt policy identity differs",
            )
            verify_ed25519(trust.bundle.trusted_root, row[0], row[1])
        _verify_receipt(receipt, policy, trust.bundle)
        schema.install(db)
        key = (receipt.policy.raw, receipt.peer)
        prior = db.execute(
            "SELECT wire FROM membership_receipt WHERE policy=? AND peer=?", key
        ).fetchone()
        if prior is None:
            db.execute("INSERT INTO membership_receipt VALUES(?,?,?)", (*key, raw))
        else:
            # Even a different valid signature covers the same exact attestation.
            retained = MembershipReceipt.parse(prior[0])
            require(
                retained.peer == receipt.peer,
                Code.INTEGRITY,
                "retained receipt peer differs",
            )
            _verify_receipt(retained, policy, trust.bundle)
            store._seal()
        return receipt, is_current, prior is None


def membership_receipts(
    reader: GovernedWorkflowReader,
) -> tuple[RequiredReview, frozenset[bytes]]:
    store = reader._metadata
    with store._reader(), store._connection() as db:
        trust, policy = _membership(db, store.repository)
        if not schema.present(db):
            return policy, frozenset()
        confirmed = set()
        for peer, wire in db.execute(
            "SELECT peer,wire FROM membership_receipt WHERE policy=? ORDER BY peer",
            (policy.identity.raw,),
        ):
            receipt = MembershipReceipt.parse(wire)
            require(
                receipt.peer == peer, Code.INTEGRITY, "retained receipt peer differs"
            )
            _verify_receipt(receipt, policy, trust.bundle)
            confirmed.add(peer)
        return policy, frozenset(confirmed)
