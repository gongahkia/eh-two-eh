"""Durable publication, isolated receipt and exact local acceptance."""

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import codec
from . import reference_composed_schema as composed_schema
from . import reference_workflow_schema as schema
from .acceptance_reference import AcceptanceIntent, SignedAcceptance, verify_acceptance
from .acceptance_reference import _intent as _direct_intent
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
)
from .detached_store import UnknownProfile
from .errors import Code, ContentError, require
from .identities import (
    CaptureId,
    RecordId,
    RepositoryId,
    SnapshotId,
    WorkspaceId,
)
from .managed_rebind import (
    ReboundRestoreReader,
    ReboundRestoreStore,
    _ReboundReaderMetadata,
    _ReboundWriterMetadata,
)
from .object_files import StoreError
from .private_store import _key
from .public_projection import Selection, project_public
from .publication_preview import SavedPublicationPreview
from .reference_acceptance import ComposedIntent, SignedComposition
from .reference_bootstrap import ReferenceBootstrap, bootstrap_intent
from .reference_composition import SelectionPreview, compose_selection, exact_selection
from .signing_provider import ExternalEd25519Signer, verify_ed25519
from .snapshot_packet import SnapshotPacket, freeze_snapshot, verify_snapshot_packet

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


class ReferenceWorkflowReader(ReboundRestoreReader):
    def accepted(self) -> VerifiedBasis:
        with self._metadata._reader(), self._metadata._connection() as db:
            return _accepted(db, self._metadata.repository)

    def preview_selection(self, selected: tuple[RecordId, ...]) -> SelectionPreview:
        store = self._metadata
        with store._reader():
            with store._connection() as db:
                db.execute("BEGIN")
                parent, candidates, _ = _selection(db, store.repository, selected)
            preview, _ = compose_selection(parent, candidates, store._files.read)
        return preview

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        metadata: _ReaderMetadata
        try:
            metadata = _ComposedReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        except UnknownProfile:
            metadata = _ReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        return cls(metadata)


@dataclass(frozen=True)
class ReferenceOffer:
    capabilities: bytes
    candidate: bytes
    packet: SnapshotPacket


@dataclass(frozen=True)
class _Trust:
    generation: int
    records: tuple[bytes, ...]
    bundle: AuthorityBundle


@dataclass(frozen=True)
class _ReviewGuard:
    context: RecordId | None = None
    serial: int | None = None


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
        return cls(_ComposedMetadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        metadata: _Metadata
        try:
            metadata = _ComposedMetadata.open(path, repository, timeout=timeout)
        except UnknownProfile:
            metadata = _Metadata.open(path, repository, timeout=timeout)
        return cls(metadata)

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
                db.execute(
                    "INSERT INTO workflow_authority VALUES(?,?,?)",
                    (
                        0 if old is None else old.generation + 1,
                        root,
                        codec.encode(list(normalized)),
                    ),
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
            store.profile in (schema.PROFILE, composed_schema.PROFILE),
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
            store.profile in (schema.PROFILE, composed_schema.PROFILE),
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

    def _basis(
        self, db: sqlite3.Connection, kind: BasisKind, record: RecordId
    ) -> VerifiedBasis:
        if kind is BasisKind.ACCEPTED:
            row = db.execute(
                "SELECT snapshot FROM workflow_basis WHERE record=?", (record.raw,)
            ).fetchone()
            require(
                row is not None, Code.UNAVAILABLE, "missing exact local accepted basis"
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
        self, space: WorkspaceId, key: bytes, signer: ExternalEd25519Signer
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

    def offer(self, record: RecordId) -> ReferenceOffer:
        store = self._metadata
        with store._reader():
            with store._connection(read_only=False) as db:
                candidate = _read_candidate(db, record)
                trust = self._authority(db)
            require(
                trust is not None,
                Code.UNAVAILABLE,
                "repository has no pinned authority",
            )
            assert trust is not None
            intent = candidate.intent
            key = trust.bundle.historical_key(
                intent.epoch, intent.author, Permission.PUBLISH
            )
            verify_ed25519(key, intent.signing_bytes(), candidate.signature)
            packet = freeze_snapshot(intent.state, store._files.read)
            return ReferenceOffer(_CAPABILITIES, candidate.encode(), packet)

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
                if existing is None:
                    basis = self._basis(db, intent.basis.kind, intent.basis.record)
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
                verify_snapshot_packet(intent.state, offer.packet)
                store._seal()
                return candidate.identity
            require(
                trust is not None,
                Code.UNAVAILABLE,
                "repository has no pinned authority",
            )
            assert trust is not None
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

    def _supports_composition(self) -> bool:
        return self._metadata.profile == composed_schema.PROFILE

    def _prepare_composition_review(
        self,
        preview: SelectionPreview,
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

    def _replay_acceptance(
        self,
        db: sqlite3.Connection,
        key: bytes,
        wire: bytes,
        result: VerifiedBasis,
        selected: tuple[RecordId, ...] = (),
    ) -> bool:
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
        intent: AcceptanceIntent | ComposedIntent,
        signer: ExternalEd25519Signer,
    ) -> VerifiedBasis:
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
                    if direct is not None and composed is not None:
                        raise StoreError("InvalidStore", "duplicate acceptance key")
                if direct is not None or composed is not None:
                    prior = (
                        SignedAcceptance.decode(direct[0])
                        if direct is not None
                        else SignedComposition.decode_if_composed(composed[0])
                        if composed is not None
                        else None
                    )
                    if prior is None or prior.intent != intent:
                        raise StoreError(
                            "RequestMismatch", "original acceptance key differs"
                        )
                    return self.accept(key, prior)
                self._qualify_intent(intent)
            signature = signer.sign_exact(intent.signing_bytes())
            signed = (
                SignedComposition(intent, signature)
                if isinstance(intent, ComposedIntent)
                else SignedAcceptance(intent, signature)
            )
            return self.accept(key, signed)

    def _qualify_intent(self, intent: AcceptanceIntent | ComposedIntent) -> None:
        store = self._metadata
        identities = (
            intent.selected
            if isinstance(intent, ComposedIntent)
            else (intent.selected,)
        )
        with store._connection(read_only=False) as db:
            db.execute("BEGIN")
            parent, candidates, trust = _selection(db, store.repository, identities)
        if parent != intent.parent:
            raise StoreError("Stale", "reference branch advanced")
        trust.bundle.admission_key(intent.epoch, intent.author, Permission.BRANCH)
        trust.bundle.admission_key(intent.epoch, intent.author, Permission.ACCEPT)
        if isinstance(intent, ComposedIntent):
            require(
                self._supports_composition(),
                Code.UNSUPPORTED,
                "composed acceptance profile required",
            )
            preview, _ = compose_selection(parent, candidates, store._files.read)
            require(
                preview.state == intent.result,
                Code.INTEGRITY,
                "signing intent differs from the exact ready selection",
            )
            guard = self._prepare_composition_review(preview, candidates, trust)
            require(
                guard.context == intent.review_context,
                Code.INTEGRITY,
                "signing intent differs from the current review context",
            )
            return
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

    def accept(
        self, key: bytes, signed: SignedAcceptance | SignedComposition
    ) -> VerifiedBasis:
        _key(key)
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
                if self._replay_acceptance(db, key, wire, result):
                    store._seal()
                    return result
                candidate = _read_candidate(db, intent.selected)
                trust = self._authority(db)
            current = self.accepted()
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
                    return result
                _check_generation(db, trust.generation)
                self._check_review(db, guard)
                if db.execute("SELECT current FROM workflow_branch").fetchone() != (
                    current.record.raw,
                ):
                    raise StoreError("Stale", "reference branch advanced")
                db.execute(
                    "INSERT INTO workflow_basis VALUES(?,?)",
                    (record.raw, result.state.raw),
                )
                db.execute(
                    "INSERT INTO workflow_accepted VALUES(?,?,?,?,?)",
                    (key, record.raw, current.record.raw, candidate.identity.raw, wire),
                )
                db.execute("UPDATE workflow_branch SET current=?", (record.raw,))
            return result

    def _accept_composition(
        self, key: bytes, signed: SignedComposition
    ) -> VerifiedBasis:
        store = self._metadata
        require(
            self._supports_composition(),
            Code.UNSUPPORTED,
            "this store profile does not admit composed acceptance",
        )
        intent = signed.intent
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
                    return result
                parent, candidates, trust = _selection(
                    db, store.repository, intent.selected
                )
            if parent != intent.parent:
                raise StoreError("Stale", "reference branch advanced")
            trust.bundle.admission_key(intent.epoch, intent.author, Permission.BRANCH)
            signer = trust.bundle.admission_key(
                intent.epoch, intent.author, Permission.ACCEPT
            )
            verify_ed25519(signer, intent.signing_bytes(), signed.signature)
            preview, objects = compose_selection(parent, candidates, store._files.read)
            require(
                preview.state is not None and preview.state == intent.result,
                Code.INTEGRITY,
                "signed result differs from the exact ready selection",
            )
            guard = self._prepare_composition_review(preview, candidates, trust)
            require(
                guard.context == intent.review_context,
                Code.INTEGRITY,
                "signed composition differs from the current review context",
            )
            store._publish(result.state, objects.get, reuse_existing=True)
            store._event("workflow-compose-before-requalify")
            with store._transaction("workflow-compose") as db:
                if self._replay_acceptance(db, key, wire, result, intent.selected):
                    return result
                _check_generation(db, trust.generation)
                self._check_review(db, guard)
                if _accepted(db, store.repository) != parent:
                    raise StoreError("Stale", "reference branch advanced")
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
                db.execute("UPDATE workflow_branch SET current=?", (record.raw,))
            return result
