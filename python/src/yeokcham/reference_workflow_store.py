"""Durable publication, isolated receipt and exact local acceptance."""

import hashlib
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self

from . import codec
from . import reference_composed_schema as composed_schema
from . import reference_peer_schema as peer_schema
from . import reference_workflow_schema as schema
from .acceptance_reference import AcceptanceIntent, SignedAcceptance, verify_acceptance
from .acceptance_reference import _intent as _direct_intent
from .attachment_control import AttachmentToken
from .attachment_reader import _AttachmentMetadata
from .attachment_writer import AttachmentReceipt
from .authority_bundle import (
    AuthorityBundle,
    EpochId,
    Permission,
    verify_authority_bundle,
    verify_authority_extension,
)
from .candidate_reference import (
    BasisKind,
    CandidateIntent,
    SignedCandidate,
    TopicId,
    VerifiedBasis,
    VerifiedCandidate,
    candidate_intent,
    stage_candidate,
    verify_compact_candidate_packet,
)
from .composition import Path as RawPath
from .detached_store import SpaceState, UnknownProfile
from .errors import Code, ContentError, require
from .identities import (
    CaptureId,
    ContentId,
    RecordId,
    RepositoryId,
    SnapshotId,
    StoredObjectId,
    WorkspaceId,
)
from .managed_rebind import (
    ReboundRestoreReader,
    ReboundRestoreStore,
    _ReboundReaderMetadata,
    _ReboundWriterMetadata,
)
from .normalization import Result, normalize
from .object_files import StoreError
from .private_store import CaptureResult, _key
from .public_projection import Selection, project_public
from .publication_preview import SavedPublicationPreview
from .publication_reference import PublicationReference, verify_publication
from .reference_acceptance import ComposedIntent, SignedComposition
from .reference_bootstrap import ReferenceBootstrap, bootstrap_intent
from .reference_composition import (
    LIMITS,
    SelectionPreview,
    _short_conflict_lines,
    compose_selection,
    directly_based,
    distinct_topics,
    exact_selection,
    finish_selection,
    selection_resolutions,
)
from .reference_history import (
    AcceptedRecord,
    GovernanceEvidence,
    HistoryCheckpoint,
    HistoryControl,
    HistoryGraph,
    HistoryHeader,
    HistoryOffer,
    ReadAheadResolver,
    Resolver,
    SignedAccepted,
    accepted_envelope,
    bound_metadata,
    freeze_history_objects,
    parse_control,
    record_state,
    resolve_history,
    verify_header,
    verify_incremental_content,
    verify_offer,
    verify_reviewed_contributors,
)
from .reference_history_db import (
    PeerStatus,
    ReconciliationPreview,
    control_at,
    genesis,
    head_set,
    install_record,
    load_graph,
)
from .reference_reconcile import (
    MAX_CHOICES,
    HeadChoice,
    ReconcileIntent,
    SignedReconciliation,
    context_id,
)
from .save_reference import SaveReference, fork_origin
from .signing_provider import ExternalEd25519Signer, verify_ed25519
from .snapshot_packet import (
    SnapshotPacket,
    freeze_snapshot,
    read_snapshot_basis,
    verify_snapshot_packet,
)

_CAPABILITIES = codec.encode(
    [2, b"path-frontiers-v1", b"line-hunks-v1", b"reference-direct-v1"]
)


class _Metadata(_ReboundWriterMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)


class _ReaderMetadata(_ReboundReaderMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)


class _ComposedMetadata(_Metadata):
    profile = composed_schema.PROFILE
    _marker_prefix = composed_schema.MARKER
    _expected_schema = staticmethod(composed_schema.expected_schema)
    _install_schema = staticmethod(composed_schema.install)


class _ComposedReaderMetadata(_ReaderMetadata):
    profile = composed_schema.PROFILE
    _marker_prefix = composed_schema.MARKER
    _expected_schema = staticmethod(composed_schema.expected_schema)


class _PeerMetadata(_ComposedMetadata):
    _seeded_attachment = True
    _peer_history = True
    profile = peer_schema.PROFILE
    _marker_prefix = peer_schema.MARKER
    _expected_schema = staticmethod(peer_schema.expected_schema)
    _install_schema = staticmethod(peer_schema.install)


class _PeerReaderMetadata(_ComposedReaderMetadata):
    _seeded_attachment = True
    _peer_history = True
    profile = peer_schema.PROFILE
    _marker_prefix = peer_schema.MARKER
    _expected_schema = staticmethod(peer_schema.expected_schema)


class ReferenceWorkflowReader(ReboundRestoreReader):
    def accepted(self) -> VerifiedBasis:
        with self._metadata._reader(), self._metadata._connection() as db:
            return _accepted(db, self._metadata.repository)

    def peer_status(self, space: WorkspaceId | None = None) -> PeerStatus:
        store = self._metadata
        with store._reader(), store._connection() as db:
            db.execute("BEGIN")
            return self._peer_status(db, space)

    def _peer_status(
        self, db: sqlite3.Connection, space: WorkspaceId | None
    ) -> PeerStatus:
        store = self._metadata
        current = _accepted(db, store.repository)
        return PeerStatus(
            current,
            head_set(db, current.record, peer=store._peer_history),
            None if space is None else _checkout_basis(db, store, space),
        )

    def preview_selection(
        self,
        selected: tuple[RecordId, ...],
        *,
        choices: tuple[tuple[RawPath, RecordId], ...] = (),
    ) -> SelectionPreview:
        preview, _ = self.preview_selection_objects(selected, choices=choices)
        return preview

    def published_revision(self, record: RecordId) -> SignedCandidate:
        store = self._metadata
        with store._reader(), store._connection() as db:
            db.execute("BEGIN")
            _, (candidate,), _ = _selection(db, store.repository, (record,))
            return candidate

    def prepared_publication(self, reference: PublicationReference) -> CandidateIntent:
        store = self._metadata
        require(
            reference.repository == store.repository,
            Code.INTEGRITY,
            "publication reference names another repository",
        )
        with store._reader(), store._connection() as db:
            row = db.execute(
                "SELECT intent,snapshot FROM workflow_outbox WHERE space=? AND key=?",
                (reference.space.raw, reference.key),
            ).fetchone()
        if row is None:
            raise ContentError(
                Code.UNAVAILABLE, "no prepared publication for this reference"
            )
        raw, snapshot = row
        verify_publication(raw, reference.intent_digest)
        intent = CandidateIntent.parse(raw)
        require(
            intent.repository == store.repository and intent.state.raw == snapshot,
            Code.INTEGRITY,
            "prepared publication repository or State differs",
        )
        return intent

    def preview_selection_objects(
        self,
        selected: tuple[RecordId, ...],
        *,
        choices: tuple[tuple[RawPath, RecordId], ...] = (),
    ) -> tuple[SelectionPreview, dict[StoredObjectId, bytes]]:
        """Return the verified selection and its transient frames for read-only inspection."""
        store = self._metadata
        if choices:
            _require_proposal_resolution(store, selected)
        with store._reader():
            with store._connection() as db:
                db.execute("BEGIN")
                local = _accepted(db, store.repository)
                heads = head_set(db, local.record, peer=store._peer_history)
                if heads != (local.record,):
                    return SelectionPreview(
                        local,
                        exact_selection(selected),
                        Result(
                            "ChoiceRequired",
                            reason=(
                                "Shared review is behind. Run yeokcham-v2 catch-up. "
                                "To inspect a signed offer, use preview RECORD --published."
                                if len(heads) == 1
                                else "accepted heads require reconciliation"
                            ),
                        ),
                    ), {}
                parent, candidates, trust = _selection(db, store.repository, selected)
                history = _selection_history(
                    db, store, parent, candidates, resolve=bool(choices)
                )
            preview, objects = _compose_exact(
                store, parent, candidates, trust, history, choices=choices
            )
            return replace(
                preview,
                signing_keys=tuple(
                    (candidate.identity, candidate.intent.author)
                    for candidate in candidates
                ),
            ), objects

    def preview_reconciliation(
        self,
        choices: tuple[tuple[RawPath, RecordId], ...] = (),
    ) -> ReconciliationPreview:
        store = self._metadata
        require(
            store._peer_history,
            Code.UNSUPPORTED,
            "reconciliation needs the peer profile",
        )
        require(
            len(choices) <= MAX_CHOICES
            and len({path for path, _ in choices}) == len(choices),
            Code.INVALID_CONTENT,
            "duplicate or over-budget reconciliation choices",
        )
        with store._reader():
            with store._connection() as db:
                db.execute("BEGIN")
                status, graph, trust = _reconciliation_inputs(
                    db, store.repository, reviewed=store._governed_history
                )
            graph.verify_records(trust.bundle, store._files.read, incremental=True)
            facts = graph.facts(store._files.read) if len(status.heads) > 1 else None
            result, snapshot, _ = resolve_history(
                graph, store._files.read, (), loaded_facts=facts
            )
            exact: list[HeadChoice] = []
            if choices:
                contexts = {context.path: context for context in result.conflicts}
                for path, head in sorted(choices):
                    context = contexts.get(path)
                    require(
                        context is not None and head in status.heads,
                        Code.INVALID_CONTENT,
                        "choice does not name an exact conflict and head",
                    )
                    assert context is not None
                    exact.append(HeadChoice(path, head, context_id(context)))
                result, snapshot, _ = resolve_history(
                    graph, store._files.read, tuple(exact), loaded_facts=facts
                )
            lines = _short_conflict_lines((), result, facts or (), status.heads)
            return ReconciliationPreview(status, result, snapshot, tuple(exact), lines)

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        for metadata in (_PeerReaderMetadata, _ComposedReaderMetadata):
            try:
                return cls(
                    metadata.open(path, repository, timeout=timeout, read_only=True)
                )
            except UnknownProfile:
                pass
        return cls(
            _ReaderMetadata.open(path, repository, timeout=timeout, read_only=True)
        )


@dataclass(frozen=True)
class ReferenceOffer:
    capabilities: bytes
    candidate: bytes
    packet: SnapshotPacket
    compact: bool = False


@dataclass(frozen=True)
class AcceptanceReceipt:
    basis: VerifiedBasis
    replayed: bool


@dataclass(frozen=True)
class _Trust:
    generation: int
    records: tuple[bytes, ...]
    bundle: AuthorityBundle


@dataclass(frozen=True)
class _ReviewGuard:
    context: RecordId | None = None
    serial: int | None = None
    policy: RecordId | None = None
    proof: bytes | None = None


def _accepted(db: sqlite3.Connection, repository: RepositoryId) -> VerifiedBasis:
    row = db.execute("""
        SELECT b.record,b.snapshot FROM workflow_branch h
         JOIN workflow_basis b ON b.record=h.current WHERE h.singleton=1
    """).fetchone()
    require(row is not None, Code.UNAVAILABLE, "missing reference branch")
    assert row is not None
    return VerifiedBasis(
        repository, BasisKind.ACCEPTED, RecordId(row[0]), SnapshotId(row[1])
    )


def _checkout_basis(
    db: sqlite3.Connection,
    metadata: _AttachmentMetadata,
    space: WorkspaceId,
    *,
    capture: CaptureId | None = None,
) -> VerifiedBasis | None:
    if not metadata._peer_history:
        return None
    from .restore_update_schema import installed

    updates = installed(db)
    visited = set()
    while space not in visited:
        visited.add(space)
        if updates:
            if capture is None:
                capture = metadata._state(db, space).cursor
            if (
                capture is not None
                and db.execute(
                    "SELECT 1 FROM restore_update_result WHERE space=? LIMIT 1",
                    (space.raw,),
                ).fetchone()
            ):
                updated = db.execute(
                    """WITH RECURSIVE ancestry(seq) AS (
                           VALUES(?) UNION ALL
                           SELECT s.parent FROM save s JOIN ancestry a ON a.seq=s.seq
                           WHERE s.space=? AND s.parent IS NOT NULL
                             AND NOT EXISTS(SELECT 1 FROM restore_update_result r
                                            WHERE r.space=s.space AND r.save=a.seq)
                       )
                       SELECT u.record,u.snapshot FROM ancestry a
                       JOIN restore_update_result r ON r.space=? AND r.save=a.seq
                       JOIN restore_operation o ON o.id=r.operation
                       JOIN restore_update_intent u ON u.intent=o.intent
                       LIMIT 1""",
                    (capture.sequence, space.raw, space.raw),
                ).fetchone()
                if updated is not None:
                    return VerifiedBasis(
                        metadata.repository,
                        BasisKind.ACCEPTED,
                        RecordId(updated[0]),
                        SnapshotId(updated[1]),
                    )
        row = db.execute(
            """
            SELECT b.record,b.snapshot FROM workflow_checkout c
             JOIN workflow_basis b ON b.record=c.record WHERE c.space=?
            """,
            (space.raw,),
        ).fetchone()
        if row is not None:
            return VerifiedBasis(
                metadata.repository,
                BasisKind.ACCEPTED,
                RecordId(row[0]),
                SnapshotId(row[1]),
            )
        origin = fork_origin(metadata, db, space)
        if origin is None:
            return None
        capture = origin.capture
        space = origin.capture.workspace
    raise StoreError("InvalidStore", "private starting points form a cycle")


def _install_basis(db: sqlite3.Connection, basis: VerifiedBasis) -> None:
    row = db.execute(
        """
        SELECT g.record,g.snapshot FROM workflow_branch b
          JOIN workflow_basis g ON g.record=b.genesis WHERE b.singleton=1
        """
    ).fetchone()
    if row is not None:
        if row != (basis.record.raw, basis.state.raw):
            raise StoreError("RequestMismatch", "reference seed differs")
        return
    db.execute(
        "INSERT INTO workflow_basis VALUES(?,?)",
        (basis.record.raw, basis.state.raw),
    )
    db.execute(
        "INSERT INTO workflow_branch VALUES(1,?,?)",
        (basis.record.raw, basis.record.raw),
    )


def _insert_authority(
    db: sqlite3.Connection, generation: int, root: bytes, records: tuple[bytes, ...]
) -> None:
    db.execute(
        "INSERT INTO workflow_authority VALUES(?,?,?)",
        (generation, root, codec.encode(list(records))),
    )


def _generation(db: sqlite3.Connection) -> int | None:
    number = db.execute("SELECT max(generation) FROM workflow_authority").fetchone()[0]
    if number is not None and type(number) is not int:
        raise StoreError("InvalidStore", "invalid authority generation")
    return number


def _authority(db: sqlite3.Connection, repository: RepositoryId) -> _Trust | None:
    row = db.execute(
        "SELECT generation,root,proof FROM workflow_authority ORDER BY generation DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    values = codec.decode(row[2], max_bytes=8 * 1024 * 1024, max_items=129, max_depth=2)
    if type(values) is not list or not all(type(wire) is bytes for wire in values):
        raise StoreError("InvalidStore", "malformed stored authority proof")
    records = tuple(wire for wire in values if isinstance(wire, bytes))
    bundle = verify_authority_bundle(
        repository=repository, trusted_root=row[1], records=records
    )
    return _Trust(row[0], records, bundle)


def _check_generation(db: sqlite3.Connection, expected: int | None) -> None:
    if _generation(db) != expected:
        raise StoreError("Stale", "workflow authority advanced")


def _reconciliation_inputs(
    db: sqlite3.Connection,
    repository: RepositoryId,
    *,
    reviewed: bool,
) -> tuple[PeerStatus, HistoryGraph, _Trust]:
    current = _accepted(db, repository)
    heads = head_set(db, current.record, peer=True)
    require(
        heads != (current.record,),
        Code.UNAVAILABLE,
        "local selection is already the sole head",
    )
    trust = _authority(db, repository)
    require(trust is not None, Code.UNAVAILABLE, "missing pinned authority")
    assert trust is not None
    graph = load_graph(
        db,
        repository,
        heads,
        peer=True,
        composed=True,
        incremental=True,
        reviewed=reviewed,
    )
    require(
        current.record in graph.accepted,
        Code.INTEGRITY,
        "local selection is outside accepted ancestry",
    )
    return PeerStatus(current, heads), graph, trust


def _read_candidate(db: sqlite3.Connection, identity: RecordId) -> SignedCandidate:
    row = db.execute(
        "SELECT wire,snapshot FROM workflow_candidate WHERE record=?", (identity.raw,)
    ).fetchone()
    if row is None:
        raise ContentError(Code.UNAVAILABLE, "missing admitted candidate")
    candidate = SignedCandidate.decode(row[0])
    require(
        candidate.identity == identity and candidate.intent.state.raw == row[1],
        Code.INTEGRITY,
        "candidate receipt projection",
    )
    return candidate


def _selection(
    db: sqlite3.Connection, repository: RepositoryId, selected: tuple[RecordId, ...]
) -> tuple[VerifiedBasis, tuple[SignedCandidate, ...], _Trust]:
    identities = exact_selection(selected)
    parent = _accepted(db, repository)
    trust = _authority(db, repository)
    if trust is None:
        raise ContentError(Code.UNAVAILABLE, "repository has no pinned authority")
    candidates = []
    for identity in identities:
        candidate = _read_candidate(db, identity)
        intent = candidate.intent
        key = trust.bundle.historical_key(
            intent.epoch, intent.author, Permission.PUBLISH
        )
        require(intent.repository == repository, Code.INTEGRITY, "candidate repository")
        verify_ed25519(key, intent.signing_bytes(), candidate.signature)
        candidates.append(candidate)
    return parent, tuple(candidates), trust


def _selection_history(
    db: sqlite3.Connection,
    store: _AttachmentMetadata,
    parent: VerifiedBasis,
    candidates: tuple[SignedCandidate, ...],
    *,
    resolve: bool = False,
) -> HistoryGraph | None:
    if (
        not store._peer_history
        or len(candidates) < 2
        or (not resolve and directly_based(parent, candidates))
        or not distinct_topics(candidates)
    ):
        return None
    return load_graph(
        db,
        store.repository,
        (parent.record,),
        peer=True,
        composed=True,
        incremental=True,
        reviewed=store._governed_history,
        selected=tuple(item.identity for item in candidates),
    )


def _compose_exact(
    store: _AttachmentMetadata,
    parent: VerifiedBasis,
    candidates: tuple[SignedCandidate, ...],
    trust: _Trust,
    history: HistoryGraph | None,
    *,
    choices: tuple[tuple[RawPath, RecordId], ...] = (),
) -> tuple[SelectionPreview, dict[StoredObjectId, bytes]]:
    read = store._files.read
    if history is None:
        require(
            not choices,
            Code.INVALID_CONTENT,
            "conflict resolution requires competing independent Topics",
        )
        return compose_selection(parent, candidates, read)
    history.verify_records(trust.bundle, read, incremental=True)
    if store._governed_history:
        verify_reviewed_contributors(
            candidates,
            {
                row.identity: item
                for row, item in history.records
                if isinstance(item, SignedCandidate)
            },
        )
    facts = history.facts(read)
    selected = exact_selection(tuple(item.identity for item in candidates))
    baseline = next(fact.tree for fact in facts if fact.identity == parent.record)
    result = normalize(facts, (parent.record,), selected, limits=LIMITS)
    exact, resolutions = selection_resolutions(result, parent.record, choices)
    if resolutions:
        result = normalize(
            facts, (parent.record,), selected, limits=LIMITS, resolutions=resolutions
        )
    preview, objects = finish_selection(parent, selected, baseline, result, facts)
    return replace(preview, choices=exact), objects


def _require_proposal_resolution(
    store: _AttachmentMetadata, selected: tuple[RecordId, ...]
) -> None:
    require(
        store._governed_history,
        Code.UNSUPPORTED,
        "proposal conflict resolution requires a governed store",
    )
    require(
        len(selected) >= 2,
        Code.INVALID_CONTENT,
        "proposal conflict resolution requires multiple selected revisions",
    )


def _record(db: sqlite3.Connection, candidate: SignedCandidate) -> None:
    row = db.execute(
        "SELECT wire,snapshot FROM workflow_candidate WHERE record=?",
        (candidate.identity.raw,),
    ).fetchone()
    exact = (candidate.encode(), candidate.intent.state.raw)
    if row is None:
        db.execute(
            "INSERT INTO workflow_candidate VALUES(?,?,?)",
            (candidate.identity.raw, *exact),
        )
    elif row != exact:
        raise StoreError("InvalidStore", "candidate identity has different bytes")


class ReferenceWorkflowStore(ReboundRestoreStore):
    """Keep the local reference wire separate from the public protocol registry."""

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_PeerMetadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        for metadata in (_PeerMetadata, _ComposedMetadata):
            try:
                return cls(metadata.open(path, repository, timeout=timeout))
            except UnknownProfile:
                pass
        return cls(_Metadata.open(path, repository, timeout=timeout))

    def _supports_peer_history(self) -> bool:
        return self._metadata._peer_history

    def _export_governance(
        self, db: sqlite3.Connection, graph: HistoryGraph
    ) -> tuple[RecordId | None, GovernanceEvidence | None]:
        return None, None

    def _governance_head(self, db: sqlite3.Connection) -> RecordId | None:
        return None

    def _verify_governance(
        self,
        graph: HistoryGraph,
        checkpoint: HistoryCheckpoint,
        evidence: GovernanceEvidence | None,
        trust: AuthorityBundle,
    ) -> None:
        require(
            evidence is None,
            Code.UNSUPPORTED,
            "governed history requires a governed store",
        )

    def _install_governance(
        self, db: sqlite3.Connection, evidence: GovernanceEvidence | None
    ) -> None:
        pass

    def _require_sole_head(self, db: sqlite3.Connection, selected: RecordId) -> None:
        require(
            head_set(db, selected, peer=self._supports_peer_history()) == (selected,),
            Code.UNAVAILABLE,
            "accepted heads require explicit reconciliation",
        )

    def _authority(self, db: sqlite3.Connection) -> _Trust | None:
        return _authority(db, self._metadata.repository)

    def _trust(self) -> _Trust:
        with self._metadata._connection(read_only=False) as db:
            trust = self._authority(db)
        if trust is None:
            raise ContentError(Code.UNAVAILABLE, "repository has no pinned authority")
        return trust

    def set_authority(self, root: bytes, records: tuple[bytes, ...]) -> None:
        store = self._metadata
        with store._reader():
            with store._connection(read_only=False) as db:
                old = self._authority(db)
            normalized = tuple(sorted(records))
            if old is None:
                verify_authority_bundle(
                    repository=store.repository, trusted_root=root, records=normalized
                )
            else:
                require(
                    old.bundle.trusted_root == root,
                    Code.INTEGRITY,
                    "authority root differs from local pin",
                )
                verify_authority_extension(old.bundle.checkpoint, normalized)
                if old.records == normalized:
                    with store._connection(read_only=False) as db:
                        _check_generation(db, old.generation)
                    store._seal()
                    return
            with store._transaction("workflow-authority") as db:
                _check_generation(db, None if old is None else old.generation)
                _insert_authority(
                    db, 0 if old is None else old.generation + 1, root, normalized
                )

    def seed(self, basis: VerifiedBasis, packet: SnapshotPacket) -> None:
        store = self._metadata
        require(
            basis.repository == store.repository and basis.kind is BasisKind.ACCEPTED,
            Code.INTEGRITY,
            "seed must be the locally selected accepted basis",
        )
        verified = verify_snapshot_packet(basis.state, packet)
        with store._reader():
            store._publish(basis.state, dict(verified.objects).get, reuse_existing=True)
            with store._transaction("workflow-seed") as db:
                _install_basis(db, basis)

    def offer_bootstrap(
        self, record: RecordId, signer: ExternalEd25519Signer
    ) -> ReferenceBootstrap:
        store = self._metadata
        require(
            store.profile
            in (schema.PROFILE, composed_schema.PROFILE, peer_schema.PROFILE),
            Code.UNSUPPORTED,
            "bootstrap requires an ungoverned reference store",
        )
        with store._reader():
            with store._connection(read_only=False) as db:
                basis = _accepted(db, store.repository)
                require(
                    basis.record == record
                    and db.execute("SELECT genesis FROM workflow_branch").fetchone()
                    == (record.raw,),
                    Code.UNAVAILABLE,
                    "bootstrap must be the exact current initial basis",
                )
                trust = self._authority(db)
            require(trust is not None, Code.UNAVAILABLE, "missing pinned authority")
            assert trust is not None
            epoch = trust.bundle.heads[0]
            trust.bundle.admission_key(epoch, signer.public_key, Permission.BRANCH)
            packet = freeze_snapshot(basis.state, store._files.read)
        intent = bootstrap_intent(basis, epoch, signer.public_key)
        signature = signer.sign_exact(intent)
        with store._reader(), store._connection(read_only=False) as db:
            _check_generation(db, trust.generation)
            if _accepted(db, store.repository) != basis:
                raise StoreError("Stale", "bootstrap basis changed while signing")
        return ReferenceBootstrap(intent, signature, trust.records, packet)

    def receive_bootstrap(
        self,
        offer: ReferenceBootstrap,
        *,
        root: bytes,
        record: RecordId,
        epoch: EpochId,
    ) -> VerifiedBasis:
        store = self._metadata
        require(
            store.profile
            in (schema.PROFILE, composed_schema.PROFILE, peer_schema.PROFILE),
            Code.UNSUPPORTED,
            "bootstrap requires an ungoverned reference store",
        )
        basis, packet = offer.verify(store.repository, root, record, epoch)
        normalized = tuple(sorted(offer.authority))
        proof = codec.encode(list(normalized))
        with store._reader():
            with store._connection(read_only=False) as db:
                old = self._authority(db)
                if old is not None:
                    require(
                        (old.bundle.trusted_root, old.records) == (root, normalized),
                        Code.INTEGRITY,
                        "bootstrap authority differs from local pin",
                    )
                elif db.execute("SELECT 1 FROM workflow_branch").fetchone() is not None:
                    raise StoreError(
                        "RequestMismatch", "existing basis has no authority pin"
                    )
            store._publish(basis.state, dict(packet.objects).get, reuse_existing=True)
            with store._transaction("workflow-bootstrap") as db:
                _check_generation(db, None if old is None else old.generation)
                if old is None:
                    if (
                        db.execute("SELECT 1 FROM workflow_branch").fetchone()
                        is not None
                    ):
                        raise StoreError(
                            "Stale", "initial basis changed before bootstrap"
                        )
                    db.execute(
                        "INSERT INTO workflow_authority VALUES(0,?,?)", (root, proof)
                    )
                _install_basis(db, basis)
        return basis

    def offer_history(
        self, current: RecordId, signer: ExternalEd25519Signer
    ) -> HistoryOffer:
        def prepare(graph: HistoryGraph, trust: AuthorityBundle) -> SnapshotPacket:
            packet = freeze_history_objects(
                graph.genesis.state,
                (record_state(record) for _, record in graph.records),
                self._metadata._files.read,
            )
            graph.verify_records(trust, dict(packet.objects).get)
            return packet

        header, packet = self._offer_history(current, signer, prepare)
        return HistoryOffer(
            header.checkpoint,
            header.signature,
            header.authority,
            header.controls,
            packet,
        )

    def offer_incremental(
        self,
        current: RecordId,
        signer: ExternalEd25519Signer,
        retain: Callable[[StoredObjectId, bytes], None],
    ) -> HistoryHeader:
        def prepare(graph: HistoryGraph, trust: AuthorityBundle) -> None:
            read = self._metadata._files.read
            verify_incremental_content(graph, read, retain)
            graph.verify_records(trust, read, incremental=True)

        header, _ = self._offer_history(current, signer, prepare, incremental=True)
        return header

    def _offer_history[T](
        self,
        current: RecordId,
        signer: ExternalEd25519Signer,
        prepare: Callable[[HistoryGraph, AuthorityBundle], T],
        *,
        incremental: bool = False,
    ) -> tuple[HistoryHeader, T]:
        store = self._metadata
        require(
            store.profile
            in (schema.PROFILE, composed_schema.PROFILE, peer_schema.PROFILE)
            or (incremental and store._governed_history),
            Code.UNSUPPORTED,
            "accepted history requires a compatible exchange profile",
        )
        peer = self._supports_peer_history()
        with store._reader():
            with store._connection(read_only=False) as db:
                db.execute("BEGIN")
                local = _accepted(db, store.repository)
                if local.record != current:
                    raise StoreError(
                        "Stale", "requested history must name the locally selected head"
                    )
                heads = head_set(db, current, peer=peer)
                trust = self._authority(db)
                graph = load_graph(
                    db,
                    store.repository,
                    heads,
                    peer=peer,
                    composed=self._supports_composition(),
                    incremental=incremental,
                    reviewed=store._governed_history,
                )
                policy, governance = self._export_governance(db, graph)
            require(trust is not None, Code.UNAVAILABLE, "missing pinned authority")
            assert trust is not None
            epoch = trust.bundle.heads[0]
            trust.bundle.admission_key(epoch, signer.public_key, Permission.BRANCH)
            prepared = prepare(graph, trust.bundle)

        controls = tuple(
            sorted((row for row, _ in graph.records), key=lambda row: row.identity.raw)
        )
        bound_metadata(trust.records, controls, incremental=incremental)
        checkpoint = HistoryCheckpoint(
            graph.genesis, current, heads, epoch, signer.public_key, policy
        )
        self._verify_governance(graph, checkpoint, governance, trust.bundle)
        signature = signer.sign_exact(checkpoint.signing_bytes())
        with store._reader(), store._connection(read_only=False) as db:
            db.execute("BEGIN")
            _check_generation(db, trust.generation)
            if (
                _accepted(db, store.repository) != local
                or head_set(db, current, peer=peer) != heads
                or self._governance_head(db) != policy
            ):
                raise StoreError("Stale", "accepted history changed while signing")
        return HistoryHeader(
            checkpoint, signature, trust.records, controls, governance=governance
        ), prepared

    def receive_history(
        self, offer: HistoryOffer, *, root: bytes, record: RecordId, epoch: EpochId
    ) -> PeerStatus:
        store = self._metadata
        require(
            not store._governed_history,
            Code.UNSUPPORTED,
            "governed receipt requires portable review evidence",
        )
        graph = verify_offer(
            offer, repository=store.repository, root=root, current=record, epoch=epoch
        )

        def retain() -> None:
            for identity, raw in offer.packet.objects:
                if not store._files.sync_existing(identity, raw):
                    store._files.put(identity, len(raw), iter((raw,)))
            retained = freeze_history_objects(
                graph.genesis.state,
                (record_state(item) for _, item in graph.records),
                store._files.read,
            )
            require(
                retained == offer.packet,
                Code.INTEGRITY,
                "durable history closure differs",
            )

        return self._receive_history(
            graph, offer, root=root, record=record, retain=retain
        )

    def receive_incremental(
        self,
        header: HistoryHeader,
        fetch: Resolver,
        *,
        root: bytes,
        record: RecordId,
        epoch: EpochId,
        policy: RecordId | None = None,
        on_object: Callable[[bool], None] | None = None,
    ) -> PeerStatus:
        store = self._metadata
        require(
            store._governed_history == (policy is not None),
            Code.UNSUPPORTED,
            "governed receipt requires a pinned policy and governed store",
        )
        with store._reader(), store._connection(read_only=False) as db:
            db.execute("BEGIN")

            def retained(identity: RecordId, accepted: bool) -> HistoryControl | None:
                try:
                    return control_at(db, identity, accepted, peer=True, composed=True)
                except ContentError as error:
                    if error.code is not Code.UNAVAILABLE:
                        raise
                    return None

            graph, trust = verify_header(
                header,
                repository=store.repository,
                root=root,
                current=record,
                epoch=epoch,
                incremental=True,
                policy=policy,
                retained=retained,
            )
        self._verify_governance(graph, header.checkpoint, header.governance, trust)

        def retain() -> None:
            needs_directory_sync = False
            # the verifier retains each frame immediately after checking its address
            reused = False

            def read(identity: StoredObjectId) -> bytes | None:
                nonlocal reused
                retained = store._files.read(identity)
                reused = retained is not None
                return retained if retained is not None else fetch(identity)

            def sync(identity: StoredObjectId, raw: bytes) -> None:
                nonlocal needs_directory_sync
                if store._files.sync_existing(identity, raw, sync_directory=False):
                    needs_directory_sync = True
                else:
                    store._files.put(identity, len(raw), (raw,))
                    store._event("workflow-history-object-retained")
                if on_object is not None:
                    on_object(reused)

            def prefetch(identities: Iterable[StoredObjectId]) -> None:
                assert isinstance(fetch, ReadAheadResolver)
                fetch.prefetch(
                    identity
                    for identity in identities
                    if store._files.missing_name(identity)
                )

            verify_incremental_content(
                graph,
                read,
                sync,
                prefetch=prefetch if isinstance(fetch, ReadAheadResolver) else None,
            )
            if needs_directory_sync:
                store._files.sync_existing_directory()
            # Each verifier reads exact frames from disk and checks their addresses.
            graph.verify_records(trust, store._files.read_frame, incremental=True)

        return self._receive_history(
            graph, header, root=root, record=record, retain=retain
        )

    def _receive_history(
        self,
        graph: HistoryGraph,
        offer: HistoryHeader,
        *,
        root: bytes,
        record: RecordId,
        retain: Callable[[], None],
    ) -> PeerStatus:
        require(
            self._supports_peer_history(),
            Code.UNSUPPORTED,
            "accepted history receipt requires the peer profile",
        )
        store = self._metadata
        proof = tuple(sorted(offer.authority))
        with store._reader():
            with store._connection(read_only=False) as db:
                db.execute("BEGIN")
                old = self._authority(db)
                first = genesis(db, store.repository)
            if first is not None:
                require(
                    first == graph.genesis and old is not None,
                    Code.INTEGRITY,
                    "local genesis or trust pin differs",
                )
            if old is not None:
                require(
                    old.bundle.trusted_root == root,
                    Code.INTEGRITY,
                    "local authority root differs",
                )
                verify_authority_extension(old.bundle.checkpoint, proof)
            retain()
            with store._transaction("workflow-history") as db:
                _check_generation(db, None if old is None else old.generation)
                if genesis(db, store.repository) != first:
                    raise StoreError("Stale", "accepted genesis changed during receipt")
                if old is None or old.records != proof:
                    db.execute(
                        "INSERT INTO workflow_authority VALUES(?,?,?)",
                        (
                            0 if old is None else old.generation + 1,
                            root,
                            codec.encode(list(proof)),
                        ),
                    )
                if first is None:
                    db.execute(
                        "INSERT INTO workflow_basis VALUES(?,?)",
                        (graph.genesis.record.raw, graph.genesis.state.raw),
                    )
                for row, item in graph.records:
                    if isinstance(item, AcceptedRecord):
                        install_record(db, row, item)
                    else:
                        _record(db, item)
                self._install_governance(db, offer.governance)
                if first is None:
                    db.execute(
                        "INSERT INTO workflow_branch VALUES(1,?,?)",
                        (graph.genesis.record.raw, record.raw),
                    )
                local = _accepted(db, store.repository)
                heads = head_set(db, local.record, peer=True)
                # A union of otherwise admissible packs must still have a usable graph.
                load_graph(
                    db,
                    store.repository,
                    heads,
                    peer=True,
                    composed=True,
                    incremental=True,
                    reviewed=store._governed_history,
                )
                return PeerStatus(local, heads)

    def capture_checkout(self, space: WorkspaceId, record: RecordId) -> CaptureResult:
        return self._capture_checkout(space, record, detached=True)

    def attach_checkout(
        self,
        space: WorkspaceId,
        record: RecordId,
        *,
        parent: Path,
        staging: Path,
        leaf: bytes,
        key: bytes,
        token: AttachmentToken,
    ) -> AttachmentReceipt:
        self._validate_request(key, token)
        saved = self._capture_checkout(space, record, detached=False)
        return self._attach(
            space,
            parent=parent,
            staging=staging,
            leaf=leaf,
            key=key,
            token=token,
            initial=saved.snapshot,
        )

    def attach_save(
        self,
        space: WorkspaceId,
        source: SaveReference,
        *,
        parent: Path,
        staging: Path,
        leaf: bytes,
        key: bytes,
        token: AttachmentToken,
        carried: tuple[SnapshotId, dict[StoredObjectId, bytes]] | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> AttachmentReceipt:
        """Continue an exact private Save in a separate attached Space."""
        self._validate_request(key, token)
        metadata = self._metadata
        require(
            metadata._seeded_attachment and space != source.capture.workspace,
            Code.INVALID_CONTENT,
            "continuation needs a separate Space in a seeded attachment profile",
        )
        if metadata.repository != source.repository:
            raise StoreError(
                "IdentityMismatch", "Save reference names another repository"
            )
        with metadata._reader(), metadata._connection() as db:
            captured = metadata._capture(db, source.capture)
            require(
                captured.snapshot == source.state,
                Code.INTEGRITY,
                "reference differs from the retained Save",
            )
        self.register_workspace(space)
        initial = source.state
        canonical_manifests: set[ContentId] = set()
        if progress is not None:
            progress("Verifying the retained Save.")
        with metadata._writer(space):
            metadata._append_capture_locked(
                space,
                source.state,
                metadata._files.read,
                expected=SpaceState(space, 0, None, 0),
                key=source.fork_key(),
                reuse_existing=True,
                canonical_manifests=canonical_manifests,
            )
            if carried is not None:
                initial, frames = carried
                metadata._append_capture_locked(
                    space,
                    initial,
                    lambda identity: (
                        frames.get(identity) or metadata._files.read(identity)
                    ),
                    expected=SpaceState(space, 1, CaptureId(space, 0), 1),
                    key=b"yeokcham/cli/carry-result/v1",
                    reuse_existing=True,
                    canonical_manifests=canonical_manifests,
                )
        if progress is not None:
            progress("Preparing and checking the checkout.")
        return self._attach(
            space,
            parent=parent,
            staging=staging,
            leaf=leaf,
            key=key,
            token=token,
            initial=initial,
            canonical_manifests=canonical_manifests,
        )

    def _capture_checkout(
        self, space: WorkspaceId, record: RecordId, *, detached: bool
    ) -> CaptureResult:
        require(
            self._supports_peer_history(),
            Code.UNSUPPORTED,
            "checkout needs the peer profile",
        )
        store = self._metadata
        with store._writer(space):
            with store._transaction("workflow-checkout") as db:
                basis = self._basis(db, BasisKind.ACCEPTED, record)
                bound = db.execute(
                    "SELECT record FROM workflow_checkout WHERE space=?", (space.raw,)
                ).fetchone()
                if bound is None:
                    if db.execute(
                        "SELECT 1 FROM space WHERE id=?", (space.raw,)
                    ).fetchone():
                        raise StoreError(
                            "RequestMismatch", "checkout needs a fresh detached Space"
                        )
                    db.execute("INSERT INTO space(id) VALUES(?)", (space.raw,))
                    db.execute(
                        "INSERT INTO workflow_checkout VALUES(?,?)",
                        (space.raw, record.raw),
                    )
                elif bound != (record.raw,):
                    raise StoreError(
                        "RequestMismatch",
                        "checkout Space names another accepted record",
                    )
                if (
                    detached
                    and db.execute(
                        "SELECT 1 FROM attachment_claim WHERE space=?", (space.raw,)
                    ).fetchone()
                ):
                    raise StoreError(
                        "RequestMismatch", "checkout Space has an attachment claim"
                    )
            return store._append_capture_locked(
                space,
                basis.state,
                store._files.read,
                expected=SpaceState(space, 0, None, 0),
                key=b"yeokcham/reference/checkout/v1\0" + record.raw,
                reuse_existing=True,
            )

    def _basis(
        self, db: sqlite3.Connection, kind: BasisKind, record: RecordId
    ) -> VerifiedBasis:
        if kind is BasisKind.ACCEPTED:
            row = db.execute(
                "SELECT snapshot FROM workflow_basis WHERE record=?", (record.raw,)
            ).fetchone()
            require(
                row is not None,
                Code.UNAVAILABLE,
                f"missing exact local accepted basis {record.hex()}. "
                "Receive a trusted invitation for that record and retry.",
            )
            assert row is not None
            state = SnapshotId(row[0])
        else:
            state = _read_candidate(db, record).intent.state
        return VerifiedBasis(self._metadata.repository, kind, record, state)

    def seed_save(self, source: CaptureId, record: RecordId) -> VerifiedBasis:
        store = self._metadata
        with store._reader():
            with store._connection(read_only=False) as db:
                snapshot = store._capture(db, source).snapshot
            packet = freeze_snapshot(snapshot, store._files.read)
            basis = VerifiedBasis(
                store.repository, BasisKind.ACCEPTED, record, snapshot
            )
            self.seed(basis, packet)
            return basis

    def accepted(self) -> VerifiedBasis:
        with (
            self._metadata._reader(),
            self._metadata._connection(read_only=False) as db,
        ):
            return _accepted(db, self._metadata.repository)

    def catch_up(
        self, record: RecordId, signer: ExternalEd25519Signer
    ) -> tuple[VerifiedBasis, bool]:
        """Select a sole received head using the signed reconciliation path."""
        store = self._metadata
        require(
            store._peer_history, Code.UNSUPPORTED, "catch-up needs the peer profile"
        )
        with store._reader(), store._connection() as db:
            db.execute("BEGIN")
            current = _accepted(db, store.repository)
            heads = head_set(db, current.record, peer=True)
            require(
                len(heads) == 1,
                Code.UNAVAILABLE,
                "shared history has competing accepted heads; run yeokcham-v2 workflow-status --reconcile",
            )
            if heads != (record,):
                raise StoreError(
                    "Stale", "run yeokcham-v2 catch-up for the latest received record"
                )
            if current.record == record:
                return current, False
            basis = self._basis(db, BasisKind.ACCEPTED, record)
            trust = self._authority(db)
        require(
            trust is not None and len(trust.bundle.heads) == 1,
            Code.UNAVAILABLE,
            "catch-up requires one pinned authority epoch",
        )
        assert trust is not None
        intent = ReconcileIntent(
            store.repository,
            (record,),
            basis.state,
            (),
            trust.bundle.heads[0],
            signer.public_key,
        )
        key = b"yeokcham/cli/catch-up/v1\0" + record.raw + signer.public_key
        receipt = self.accept_intent_receipt(key, intent, signer)
        return receipt.basis, not receipt.replayed

    def reserve_share(
        self,
        source: CaptureId,
        key: bytes,
        selections: tuple[Selection, ...],
        author: bytes,
    ) -> CandidateIntent:
        """Start an independent Topic, retaining its original basis and epoch on retry."""
        _key(key)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT intent FROM workflow_outbox WHERE space=? AND key=?",
                (source.workspace.raw, key),
            ).fetchone()
            if row is None:
                basis = _checkout_basis(
                    db, metadata, source.workspace, capture=source
                ) or _accepted(db, metadata.repository)
        if row is None:
            heads = self._trust().bundle.heads
            require(
                len(heads) == 1,
                Code.INTEGRITY,
                "share needs one pinned authority epoch",
            )
            epoch = heads[0]
        else:
            original = CandidateIntent.parse(row[0])
            basis, epoch = original.basis, original.epoch
        topic = TopicId(
            hashlib.sha256(
                codec.encode(
                    [
                        b"yeokcham/cli/share-topic/v1",
                        metadata.repository.raw,
                        source.workspace.raw,
                        key,
                    ]
                )
            ).digest()[: TopicId.size]
        )
        return self.reserve(
            source,
            key,
            topic=topic,
            previous=None,
            basis=basis,
            selections=selections,
            epoch=epoch,
            author=author,
        )

    def reserve(
        self,
        source: CaptureId,
        key: bytes,
        *,
        topic: TopicId,
        previous: RecordId | None,
        basis: VerifiedBasis,
        selections: tuple[Selection, ...],
        epoch: EpochId,
        author: bytes,
    ) -> CandidateIntent:
        _key(key)
        store = self._metadata
        choices = sorted(selections, key=lambda item: item.path)
        selected: list[codec.Value] = [
            [list(item.path), item.delete] for item in choices
        ]
        require(
            basis.repository == store.repository,
            Code.INTEGRITY,
            "local workflow repository",
        )
        request = hashlib.sha256(
            codec.encode(
                [
                    source.sequence,
                    topic.raw,
                    None if previous is None else previous.raw,
                    int(basis.kind),
                    basis.record.raw,
                    basis.state.raw,
                    selected,
                    epoch.raw,
                    author,
                ]
            )
        ).digest()
        with store._writer(source.workspace):
            with store._connection(read_only=False) as db:
                row = db.execute(
                    "SELECT request,intent FROM workflow_outbox WHERE space=? AND key=?",
                    (source.workspace.raw, key),
                ).fetchone()
                if row is not None:
                    if row[0] != request:
                        raise StoreError(
                            "RequestMismatch", "original publication key differs"
                        )
                    store._seal()
                    return CandidateIntent.parse(row[1])
                require(
                    self._basis(db, basis.kind, basis.record) == basis,
                    Code.INTEGRITY,
                    "publication basis changed",
                )
                capture = store._capture(db, source)
                if previous is not None:
                    prior = _read_candidate(db, previous)
                    require(
                        prior.intent.topic == topic,
                        Code.INTEGRITY,
                        "publication predecessor Topic differs",
                    )
            trust = self._trust()
            projection = project_public(
                basis=basis.state,
                public=store._files.read,
                source=capture.snapshot,
                private=store._files.read,
                selections=tuple(choices),
            )
            intent = candidate_intent(
                SavedPublicationPreview(
                    store.repository, capture, tuple(choices), projection
                ),
                topic=topic,
                previous=previous,
                basis=basis,
                authority=trust.bundle,
                expected_epoch=epoch,
                author=author,
            )
            store._publish(
                intent.state, dict(projection.new_trees).get, reuse_existing=True
            )
            with store._transaction("workflow-reserve") as db:
                _check_generation(db, trust.generation)
                db.execute(
                    "INSERT INTO workflow_outbox VALUES(?,?,?,?,?,?)",
                    (
                        source.workspace.raw,
                        key,
                        request,
                        source.sequence,
                        intent.signing_bytes(),
                        intent.state.raw,
                    ),
                )
            return intent

    def publish(
        self,
        space: WorkspaceId,
        key: bytes,
        signer: ExternalEd25519Signer,
        *,
        expected: RecordId | None = None,
    ) -> SignedCandidate:
        _key(key)
        store = self._metadata
        lock = hashlib.sha256(space.raw + key).hexdigest()
        with store._files.locked("workflow-sign-" + lock, exclusive=True):
            with store._reader(), store._connection(read_only=False) as db:
                row = db.execute(
                    """
                    SELECT o.intent,p.candidate,o.snapshot FROM workflow_outbox o
                    LEFT JOIN workflow_published p USING(space,key) WHERE o.space=? AND o.key=?
                """,
                    (space.raw, key),
                ).fetchone()
                require(row is not None, Code.UNAVAILABLE, "no pending publication")
                assert row is not None
                if expected is not None:
                    verify_publication(row[0], expected)
                intent = CandidateIntent.parse(row[0])
                require(
                    intent.state.raw == row[2] and signer.public_key == intent.author,
                    Code.INTEGRITY,
                    "pending publication State or signing key differs",
                )
                if row[1] is not None:
                    candidate = _read_candidate(db, RecordId(row[1]))
                    require(
                        candidate.intent == intent,
                        Code.INTEGRITY,
                        "publication result differs",
                    )
                    store._seal()
                    return candidate
                trust = self._authority(db)
            require(
                trust is not None,
                Code.UNAVAILABLE,
                "repository has no pinned authority",
            )
            assert trust is not None
            trust.bundle.admission_key(intent.epoch, intent.author, Permission.PUBLISH)
            store._event("workflow-before-signing")
            candidate = SignedCandidate(
                intent, signer.sign_exact(intent.signing_bytes())
            )
            store._event("workflow-signed-before-commit")
            with store._writer(space):
                store._verify(intent.state)
                with store._transaction("workflow-publish") as db:
                    _check_generation(db, trust.generation)
                    _record(db, candidate)
                    db.execute(
                        "INSERT INTO workflow_published VALUES(?,?,?)",
                        (space.raw, key, candidate.identity.raw),
                    )
            return candidate

    def offer(self, record: RecordId, *, compact: bool = False) -> ReferenceOffer:
        store = self._metadata
        with store._reader():
            with store._connection(read_only=False) as db:
                candidate = _read_candidate(db, record)
                trust = self._authority(db)
                intent = candidate.intent
                if compact:
                    require(
                        self._basis(db, intent.basis.kind, intent.basis.record)
                        == intent.basis,
                        Code.INTEGRITY,
                        "candidate direct basis changed",
                    )
            require(
                trust is not None,
                Code.UNAVAILABLE,
                "repository has no pinned authority",
            )
            assert trust is not None
            key = trust.bundle.historical_key(
                intent.epoch, intent.author, Permission.PUBLISH
            )
            verify_ed25519(key, intent.signing_bytes(), candidate.signature)
            packet = freeze_snapshot(intent.state, store._files.read)
            if compact:
                _, known = read_snapshot_basis(intent.basis.state, store._files.read)
                packet = replace(
                    packet,
                    objects=tuple(
                        item for item in packet.objects if item[0] not in known
                    ),
                )
            return ReferenceOffer(_CAPABILITIES, candidate.encode(), packet, compact)

    def receive(
        self, offer: ReferenceOffer, *, expected: RecordId | None = None
    ) -> RecordId:
        require(
            offer.capabilities == _CAPABILITIES,
            Code.UNSUPPORTED,
            "reference capability profile differs",
        )
        candidate = SignedCandidate.decode(offer.candidate)
        require(
            expected is None or candidate.identity == expected,
            Code.INTEGRITY,
            "offer differs from the requested record",
        )
        intent = candidate.intent
        store = self._metadata
        with store._reader():
            with store._connection(read_only=False) as db:
                existing = db.execute(
                    "SELECT wire FROM workflow_candidate WHERE record=?",
                    (candidate.identity.raw,),
                ).fetchone()
                basis = (
                    self._basis(db, intent.basis.kind, intent.basis.record)
                    if existing is None or offer.compact
                    else None
                )
                if existing is None:
                    prior = (
                        None
                        if intent.previous is None
                        else _read_candidate(db, intent.previous)
                    )
                    trust = self._authority(db)
            if existing is not None:
                require(
                    existing == (offer.candidate,),
                    Code.INTEGRITY,
                    "candidate replay differs",
                )
                if offer.compact:
                    require(
                        basis == intent.basis,
                        Code.INTEGRITY,
                        "candidate direct basis changed",
                    )
                    verify_compact_candidate_packet(
                        intent, store._files.read, offer.packet
                    )
                else:
                    verify_snapshot_packet(intent.state, offer.packet)
                store._seal()
                return candidate.identity
            require(
                trust is not None,
                Code.UNAVAILABLE,
                "repository has no pinned authority",
            )
            assert trust is not None and basis is not None
            predecessor = (
                None
                if prior is None
                else VerifiedCandidate(
                    prior.identity,
                    prior.intent,
                    freeze_snapshot(prior.intent.state, store._files.read),
                )
            )
            verified = stage_candidate(
                candidate,
                checkpoint=trust.bundle.checkpoint,
                epochs=trust.records,
                basis=basis,
                public=store._files.read,
                packet=offer.packet,
                predecessor=predecessor,
                compact=offer.compact,
            )
            store._publish(
                intent.state, dict(verified.packet.objects).get, reuse_existing=True
            )
            with store._transaction("workflow-receive") as db:
                _check_generation(db, trust.generation)
                _record(db, candidate)
            return candidate.identity

    def _prepare_review(
        self, current: VerifiedBasis, candidate: SignedCandidate, trust: _Trust
    ) -> _ReviewGuard:
        return _ReviewGuard()

    def _check_review(self, db: sqlite3.Connection, guard: _ReviewGuard) -> None:
        pass

    def _seal_review(
        self, db: sqlite3.Connection, record: RecordId, guard: _ReviewGuard
    ) -> None:
        pass

    def _supports_composition(self) -> bool:
        return self._metadata.profile in (composed_schema.PROFILE, peer_schema.PROFILE)

    def _prepare_composition_review(
        self,
        intent: ComposedIntent,
        candidates: tuple[SignedCandidate, ...],
        trust: _Trust,
    ) -> _ReviewGuard:
        return _ReviewGuard()

    def _acceptance_rows(
        self, db: sqlite3.Connection, key: bytes
    ) -> tuple[tuple[bytes, bytes] | None, tuple[bytes, bytes] | None]:
        direct = db.execute(
            "SELECT wire,result FROM workflow_accepted WHERE key=?", (key,)
        ).fetchone()
        composed = None
        if self._supports_composition():
            composed = db.execute(
                "SELECT wire,result FROM workflow_composed WHERE key=?", (key,)
            ).fetchone()
        return direct, composed

    def _reconciliation_row(
        self, db: sqlite3.Connection, key: bytes
    ) -> tuple[bytes, bytes] | None:
        if not self._supports_peer_history():
            return None
        row = db.execute(
            "SELECT wire,result FROM workflow_reconciled WHERE key=?",
            (key,),
        ).fetchone()
        return None if row is None else (row[0], row[1])

    def _replay_acceptance(
        self,
        db: sqlite3.Connection,
        key: bytes,
        wire: bytes,
        result: VerifiedBasis,
        selected: tuple[RecordId, ...] = (),
    ) -> bool:
        if self._reconciliation_row(db, key) is not None:
            raise StoreError(
                "RequestMismatch", "original acceptance key names a reconciliation"
            )
        direct, composed = self._acceptance_rows(db, key)
        if direct is None and composed is None:
            return False
        if (direct, composed) != (
            (None, (wire, result.record.raw))
            if selected
            else ((wire, result.record.raw), None)
        ):
            raise StoreError("RequestMismatch", "original acceptance key differs")
        if selected:
            rows = db.execute(
                """
                SELECT candidate FROM workflow_composed_selection
                    WHERE result=? ORDER BY candidate
                """,
                (result.record.raw,),
            ).fetchall()
            if rows != [(identity.raw,) for identity in selected]:
                raise StoreError("InvalidStore", "composed receipt selection differs")
        if self._basis(db, BasisKind.ACCEPTED, result.record) != result:
            raise StoreError("InvalidStore", "accepted receipt State differs")
        return True

    def accept_intent(
        self,
        key: bytes,
        intent: AcceptanceIntent | ComposedIntent | ReconcileIntent,
        signer: ExternalEd25519Signer,
    ) -> VerifiedBasis:
        return self.accept_intent_receipt(key, intent, signer).basis

    def accept_intent_receipt(
        self,
        key: bytes,
        intent: AcceptanceIntent | ComposedIntent | ReconcileIntent,
        signer: ExternalEd25519Signer,
    ) -> AcceptanceReceipt:
        """Qualify exact intent before signing and repeat the checks at commit."""
        _key(key)
        require(
            signer.public_key == intent.author,
            Code.INTEGRITY,
            "acceptance signer differs",
        )
        store = self._metadata
        lock = "workflow-sign-accept-" + hashlib.sha256(key).hexdigest()
        with store._files.locked(lock, exclusive=True):
            with store._reader():
                with store._connection(read_only=False) as db:
                    db.execute("BEGIN")
                    direct, composed = self._acceptance_rows(db, key)
                    rows = [
                        row
                        for row in (direct, composed, self._reconciliation_row(db, key))
                        if row is not None
                    ]
                    if len(rows) > 1:
                        raise StoreError("InvalidStore", "duplicate acceptance key")
                if rows:
                    prior = accepted_envelope(rows[0][0])
                    if prior.intent != intent:
                        raise StoreError(
                            "RequestMismatch", "original acceptance key differs"
                        )
                    return self.accept_receipt(key, prior)
                if isinstance(intent, ReconcileIntent):
                    _, trust, _ = self._qualify_reconciliation(intent)
                    self._require_reconciliation_review(intent, trust)
                else:
                    self._qualify_intent(intent)
            signature = signer.sign_exact(intent.signing_bytes())
            signed: SignedAccepted
            if isinstance(intent, ReconcileIntent):
                signed = SignedReconciliation(intent, signature)
            elif isinstance(intent, ComposedIntent):
                signed = SignedComposition(intent, signature)
            else:
                signed = SignedAcceptance(intent, signature)
            return self.accept_receipt(key, signed)

    def _qualify_intent(self, intent: AcceptanceIntent | ComposedIntent) -> None:
        if isinstance(intent, ComposedIntent):
            candidates, trust, _ = self._qualify_composition(intent)
            guard = self._prepare_composition_review(intent, candidates, trust)
            require(
                guard.context == intent.review_context,
                Code.INTEGRITY,
                "signing intent differs from the current review context",
            )
            return
        store = self._metadata
        with store._connection(read_only=False) as db:
            db.execute("BEGIN")
            parent, candidates, trust = _selection(
                db, store.repository, (intent.selected,)
            )
            self._require_sole_head(db, parent.record)
        if parent != intent.parent:
            raise StoreError("Stale", "reference branch advanced")
        trust.bundle.admission_key(intent.epoch, intent.author, Permission.BRANCH)
        trust.bundle.admission_key(intent.epoch, intent.author, Permission.ACCEPT)
        candidate = candidates[0]
        selected = VerifiedCandidate(
            candidate.identity,
            candidate.intent,
            freeze_snapshot(candidate.intent.state, store._files.read),
        )
        guard = self._prepare_review(parent, candidate, trust)
        require(
            intent
            == _direct_intent(
                parent,
                selected,
                trust.bundle,
                intent.epoch,
                intent.author,
                guard.context,
            ),
            Code.INTEGRITY,
            "signing intent differs from the exact candidate or current review context",
        )

    def accept(self, key: bytes, signed: SignedAccepted) -> VerifiedBasis:
        return self.accept_receipt(key, signed).basis

    def accept_receipt(self, key: bytes, signed: SignedAccepted) -> AcceptanceReceipt:
        _key(key)
        if isinstance(signed, SignedReconciliation):
            return self._accept_reconciliation(key, signed)
        if isinstance(signed, SignedComposition):
            return self._accept_composition(key, signed)
        store = self._metadata
        intent = signed.intent
        wire = signed.encode()
        record = RecordId(hashlib.sha256(wire).digest())
        result = VerifiedBasis(
            store.repository, BasisKind.ACCEPTED, record, intent.result
        )
        with store._reader():
            with store._connection(read_only=False) as db:
                db.execute("BEGIN")
                if self._replay_acceptance(db, key, wire, result):
                    store._seal()
                    return AcceptanceReceipt(result, replayed=True)
                candidate = _read_candidate(db, intent.selected)
                trust = self._authority(db)
                current = _accepted(db, store.repository)
                self._require_sole_head(db, current.record)
            require(
                trust is not None,
                Code.UNAVAILABLE,
                "repository has no pinned authority",
            )
            assert trust is not None
            selected = VerifiedCandidate(
                candidate.identity,
                candidate.intent,
                freeze_snapshot(candidate.intent.state, store._files.read),
            )
            trust.bundle.admission_key(intent.epoch, intent.author, Permission.BRANCH)
            guard = self._prepare_review(current, candidate, trust)
            verify_acceptance(
                signed,
                current=current,
                selected=selected,
                checkpoint=trust.bundle.checkpoint,
                epochs=trust.records,
                review_context=guard.context,
            )
            store._event("workflow-accept-before-requalify")
            with store._transaction("workflow-accept") as db:
                if self._replay_acceptance(db, key, wire, result):
                    return AcceptanceReceipt(result, replayed=True)
                _check_generation(db, trust.generation)
                self._check_review(db, guard)
                if db.execute("SELECT current FROM workflow_branch").fetchone() != (
                    current.record.raw,
                ):
                    raise StoreError("Stale", "reference branch advanced")
                self._require_sole_head(db, current.record)
                db.execute(
                    "INSERT INTO workflow_basis VALUES(?,?)",
                    (record.raw, result.state.raw),
                )
                db.execute(
                    "INSERT INTO workflow_accepted VALUES(?,?,?,?,?)",
                    (key, record.raw, current.record.raw, candidate.identity.raw, wire),
                )
                self._seal_review(db, record, guard)
                db.execute("UPDATE workflow_branch SET current=?", (record.raw,))
            return AcceptanceReceipt(result, replayed=False)

    def _qualify_composition(
        self, intent: ComposedIntent, signature: bytes | None = None
    ) -> tuple[tuple[SignedCandidate, ...], _Trust, dict[StoredObjectId, bytes]]:
        store = self._metadata
        require(
            self._supports_composition(),
            Code.UNSUPPORTED,
            "this store profile does not admit composed acceptance",
        )
        if intent.choices:
            _require_proposal_resolution(store, intent.selected)
        with store._connection(read_only=False) as db:
            db.execute("BEGIN")
            parent, candidates, trust = _selection(
                db, store.repository, intent.selected
            )
            self._require_sole_head(db, parent.record)
            if parent != intent.parent:
                raise StoreError("Stale", "reference branch advanced")
            history = _selection_history(
                db, store, parent, candidates, resolve=bool(intent.choices)
            )
        trust.bundle.admission_key(intent.epoch, intent.author, Permission.BRANCH)
        signer = trust.bundle.admission_key(
            intent.epoch, intent.author, Permission.ACCEPT
        )
        if signature is not None:
            verify_ed25519(signer, intent.signing_bytes(), signature)
        preview, objects = _compose_exact(
            store, parent, candidates, trust, history, choices=intent.choice_requests()
        )
        require(
            preview.state == intent.result,
            Code.INTEGRITY,
            "signing intent differs from the exact ready selection"
            if signature is None
            else "signed result differs from the exact ready selection",
        )
        require(
            preview.choices == intent.choices,
            Code.INTEGRITY,
            "proposal choices differ from the exact ready selection",
        )
        return candidates, trust, objects

    def _accept_composition(
        self, key: bytes, signed: SignedComposition
    ) -> AcceptanceReceipt:
        store = self._metadata
        require(
            self._supports_composition(),
            Code.UNSUPPORTED,
            "this store profile does not admit composed acceptance",
        )
        intent = signed.intent
        parent = intent.parent
        wire = signed.encode()
        record = RecordId(hashlib.sha256(wire).digest())
        result = VerifiedBasis(
            store.repository, BasisKind.ACCEPTED, record, intent.result
        )
        with store._reader():
            with store._connection(read_only=False) as db:
                db.execute("BEGIN")
                if self._replay_acceptance(db, key, wire, result, intent.selected):
                    store._seal()
                    return AcceptanceReceipt(result, replayed=True)
            candidates, trust, objects = self._qualify_composition(
                intent, signed.signature
            )
            guard = self._prepare_composition_review(intent, candidates, trust)
            require(
                guard.context == intent.review_context,
                Code.INTEGRITY,
                "signed composition differs from the current review context",
            )
            store._publish(result.state, objects.get, reuse_existing=True)
            store._event("workflow-compose-before-requalify")
            with store._transaction("workflow-compose") as db:
                if self._replay_acceptance(db, key, wire, result, intent.selected):
                    return AcceptanceReceipt(result, replayed=True)
                _check_generation(db, trust.generation)
                self._check_review(db, guard)
                if _accepted(db, store.repository) != parent:
                    raise StoreError("Stale", "reference branch advanced")
                self._require_sole_head(db, parent.record)
                db.execute(
                    "INSERT INTO workflow_basis VALUES(?,?)",
                    (record.raw, result.state.raw),
                )
                db.execute(
                    "INSERT INTO workflow_composed VALUES(?,?,?,?,?)",
                    (key, record.raw, parent.record.raw, len(intent.selected), wire),
                )
                db.executemany(
                    "INSERT INTO workflow_composed_selection VALUES(?,?)",
                    [(record.raw, identity.raw) for identity in intent.selected],
                )
                self._seal_review(db, record, guard)
                db.execute("UPDATE workflow_branch SET current=?", (record.raw,))
            return AcceptanceReceipt(result, replayed=False)

    def _qualify_reconciliation(
        self,
        intent: ReconcileIntent,
        signature: bytes | None = None,
    ) -> tuple[PeerStatus, _Trust, dict[StoredObjectId, bytes]]:
        store = self._metadata
        require(
            self._supports_peer_history(),
            Code.UNSUPPORTED,
            "reconciliation needs the peer profile",
        )
        require(
            intent.repository == store.repository,
            Code.INTEGRITY,
            "reconciliation repository differs",
        )
        with store._connection(read_only=False) as db:
            db.execute("BEGIN")
            status, graph, trust = _reconciliation_inputs(
                db, store.repository, reviewed=store._governed_history
            )
        if status.heads != intent.heads:
            raise StoreError(
                "Stale", "reconciliation must name every current accepted head"
            )
        trust.bundle.admission_key(intent.epoch, intent.author, Permission.BRANCH)
        signer = trust.bundle.admission_key(
            intent.epoch, intent.author, Permission.ACCEPT
        )
        if signature is not None:
            verify_ed25519(signer, intent.signing_bytes(), signature)
        graph.verify_records(trust.bundle, store._files.read, incremental=True)
        result, state, objects = resolve_history(
            graph, store._files.read, intent.choices
        )
        require(
            state == intent.result,
            Code.INTEGRITY,
            f"reconciliation result differs ({result.status})",
        )
        return status, trust, objects

    def _require_reconciliation_review(
        self, intent: ReconcileIntent, trust: _Trust
    ) -> _ReviewGuard:
        require(
            intent.review_context is None,
            Code.UNSUPPORTED,
            "governed reconciliation requires a governed store",
        )
        return _ReviewGuard()

    def _accept_reconciliation(
        self, key: bytes, signed: SignedReconciliation
    ) -> AcceptanceReceipt:
        require(
            self._supports_peer_history(),
            Code.UNSUPPORTED,
            "reconciliation needs the peer profile",
        )
        store = self._metadata
        wire = signed.encode()
        advances = len(signed.intent.heads) == 1
        identity = (
            signed.intent.heads[0]
            if advances
            else RecordId(hashlib.sha256(wire).digest())
        )
        result = VerifiedBasis(
            store.repository, BasisKind.ACCEPTED, identity, signed.intent.result
        )

        def replay(db: sqlite3.Connection) -> bool:
            if any(self._acceptance_rows(db, key)):
                raise StoreError(
                    "RequestMismatch", "original acceptance key has another receipt"
                )
            prior = self._reconciliation_row(db, key)
            if prior is None:
                return False
            if prior != (wire, identity.raw):
                raise StoreError(
                    "RequestMismatch", "original reconciliation key differs"
                )
            require(
                self._basis(db, BasisKind.ACCEPTED, identity) == result,
                Code.INTEGRITY,
                "reconciliation replay State differs",
            )
            return True

        with store._reader():
            with store._connection(read_only=False) as db:
                db.execute("BEGIN")
                if replay(db):
                    store._seal()
                    return AcceptanceReceipt(result, replayed=True)
            status, trust, objects = self._qualify_reconciliation(
                signed.intent, signed.signature
            )
            guard = self._require_reconciliation_review(signed.intent, trust)
            store._publish(result.state, objects.get, reuse_existing=True)
            store._event("workflow-reconcile-before-requalify")
            with store._transaction("workflow-reconcile") as db:
                if replay(db):
                    return AcceptanceReceipt(result, replayed=True)
                _check_generation(db, trust.generation)
                current = _accepted(db, store.repository)
                if (
                    current != status.current
                    or head_set(db, current.record, peer=True) != status.heads
                ):
                    raise StoreError(
                        "Stale", "accepted heads changed during reconciliation"
                    )
                if advances:
                    require(
                        self._basis(db, BasisKind.ACCEPTED, identity) == result,
                        Code.INTEGRITY,
                        "verified head State differs",
                    )
                else:
                    row = HistoryControl(identity, True, wire)
                    if guard.context is not None:
                        self._check_review(db, guard)
                    parsed = parse_control(row, reviewed=store._governed_history)
                    assert isinstance(parsed, AcceptedRecord)
                    install_record(db, row, parsed)
                    self._seal_review(db, identity, guard)
                db.execute(
                    "INSERT INTO workflow_reconciled VALUES(?,?,?,?)",
                    (key, identity.raw, current.record.raw, wire),
                )
                db.execute("UPDATE workflow_branch SET current=?", (identity.raw,))
            return AcceptanceReceipt(result, replayed=False)
