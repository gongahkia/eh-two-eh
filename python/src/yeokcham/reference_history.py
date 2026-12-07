"""Verify portable, bounded accepted history before installing it on a peer."""

import hashlib
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import lru_cache

from . import codec, content
from .acceptance_reference import SignedAcceptance
from .authority_bundle import (
    AuthorityBundle,
    EpochId,
    Permission,
    verify_authority_bundle,
)
from .candidate_reference import BasisKind, SignedCandidate, VerifiedBasis
from .composition import Path
from .errors import Code, ContentError, require
from .identities import RecordId, RepositoryId, SnapshotId, StoredObjectId
from .normalization import Fact, Resolution, Result, normalize
from .public_projection import changed_scope
from .reference_acceptance import SignedComposition
from .reference_composition import (
    LIMITS,
    baseline_facts,
    selection_resolutions,
    tree_reader,
    write_tree,
)
from .reference_reconcile import (
    MAX_CHOICES,
    HeadChoice,
    ReconcileIntent,
    SignedReconciliation,
    context_id,
)
from .signing_provider import verify_ed25519
from .snapshot_packet import _MAX_BYTES, _MAX_OBJECTS, SnapshotPacket

_DOMAIN = b"yeokcham/reference/accepted-checkpoint/v2\0"
_GOVERNED_DOMAIN = b"yeokcham/reference/governed-checkpoint/v2\0"
HISTORY_CAPABILITIES = codec.encode(
    [2, b"path-frontiers-v1", b"line-hunks-v1", b"accepted-history-v1"]
)
MAX_CONTROLS = 256
MAX_CONTROL_BYTES = 2 * 1024 * 1024
MAX_HISTORY_METADATA = 2 * 1024 * 1024 - 16384
MAX_INCREMENTAL_CONTROLS = 8192
MAX_INCREMENTAL_METADATA = 16 * 1024 * 1024
MAX_INCREMENTAL_OBJECTS = 262144
MAX_INCREMENTAL_BYTES = 4 * 1024 * 1024 * 1024
_MAX_HISTORY_PATHS = 262144
_MAX_INCREMENTAL_PATH_WORK = 4 * 1024 * 1024

Resolver = Callable[[StoredObjectId], bytes | None]
SignedAccepted = SignedAcceptance | SignedComposition | SignedReconciliation


@dataclass(frozen=True)
class ReadAheadResolver:
    read: Resolver
    prefetch: Callable[[Iterable[StoredObjectId]], None]

    def __call__(self, identity: StoredObjectId) -> bytes | None:
        return self.read(identity)


def ordered(ids: Iterable[RecordId]) -> tuple[RecordId, ...]:
    return tuple(sorted(ids, key=lambda record: record.raw))


@dataclass(frozen=True)
class HistoryCheckpoint:
    genesis: VerifiedBasis
    current: RecordId
    heads: tuple[RecordId, ...]
    epoch: EpochId
    author: bytes
    policy: RecordId | None = None

    def signing_bytes(self) -> bytes:
        require(
            self.genesis.kind is BasisKind.ACCEPTED
            and 1 <= len(self.heads) <= LIMITS.fanout
            and self.heads == ordered(set(self.heads))
            and len(self.author) == 32,
            Code.INVALID_CONTENT,
            "invalid accepted history checkpoint",
        )
        fields: dict[int, codec.Value] = {
            0: 2,
            1: self.genesis.repository.raw,
            2: self.genesis.record.raw,
            3: self.genesis.state.raw,
            4: self.current.raw,
            5: [head.raw for head in self.heads],
            6: self.epoch.raw,
            7: self.author,
        }
        if self.policy is not None:
            fields[8] = self.policy.raw
        return (_DOMAIN if self.policy is None else _GOVERNED_DOMAIN) + codec.encode(
            fields
        )

    @classmethod
    def decode(cls, wire: bytes) -> "HistoryCheckpoint":
        governed = wire.startswith(_GOVERNED_DOMAIN)
        domain = _GOVERNED_DOMAIN if governed else _DOMAIN
        require(
            wire.startswith(domain),
            Code.UNSUPPORTED,
            "accepted history checkpoint domain",
        )
        body = codec.decode(
            wire[len(domain) :], max_bytes=4096, max_items=128, max_depth=3
        )
        if (
            type(body) is not dict
            or tuple(body) != tuple(range(9 if governed else 8))
            or type(body[5]) is not list
        ):
            raise ContentError(
                Code.INVALID_ENCODING, "accepted history checkpoint fields"
            )
        checkpoint = cls(
            VerifiedBasis(
                RepositoryId(content.reference(body[1])),
                BasisKind.ACCEPTED,
                RecordId(content.reference(body[2])),
                SnapshotId(content.reference(body[3])),
            ),
            RecordId(content.reference(body[4])),
            tuple(RecordId(content.reference(head)) for head in body[5]),
            EpochId(content.reference(body[6])),
            content.reference(body[7]),
            RecordId(content.reference(body[8])) if governed else None,
        )
        require(
            checkpoint.signing_bytes() == wire,
            Code.NONCANONICAL,
            "history checkpoint bytes",
        )
        return checkpoint


@dataclass(frozen=True)
class HistoryControl:
    identity: RecordId
    accepted: bool
    wire: bytes


@dataclass(frozen=True)
class GovernanceEvidence:
    policies: tuple[tuple[bytes, bytes], ...]
    receipts: tuple[tuple[RecordId, bytes], ...]


@dataclass(frozen=True)
class HistoryHeader:
    checkpoint: HistoryCheckpoint
    signature: bytes
    authority: tuple[bytes, ...]
    controls: tuple[HistoryControl, ...]
    governance: GovernanceEvidence | None = field(default=None, kw_only=True)


@dataclass(frozen=True)
class AddressedHistoryHeader(HistoryHeader):
    fetch_control: Callable[[RecordId], bytes] = field(kw_only=True, repr=False)


@dataclass(frozen=True)
class HistoryOffer(HistoryHeader):
    packet: SnapshotPacket


def bound_metadata(
    authority: tuple[bytes, ...],
    controls: tuple[HistoryControl, ...],
    *,
    incremental: bool = False,
) -> None:
    # The framing limit includes the checkpoint, signature and structural overhead.
    require(
        len(authority) <= 128
        and len(controls) <= (MAX_INCREMENTAL_CONTROLS if incremental else MAX_CONTROLS)
        and sum(map(len, authority)) + sum(len(row.wire) for row in controls)
        <= (
            MAX_INCREMENTAL_METADATA - 512 * 1024
            if incremental
            else MAX_HISTORY_METADATA
        ),
        Code.RESOURCE_LIMIT,
        "accepted history metadata budget",
    )


def accepted_envelope(wire: bytes) -> SignedAccepted:
    return (
        SignedReconciliation.decode_if_reconcile(wire)
        or SignedComposition.decode_if_composed(wire)
        or SignedAcceptance.decode(wire)
    )


@dataclass(frozen=True)
class AcceptedRecord:
    signed: SignedAccepted
    parents: tuple[RecordId, ...]
    selected: tuple[RecordId, ...]
    state: SnapshotId


def parse_control(
    row: HistoryControl, *, reviewed: bool = False
) -> AcceptedRecord | SignedCandidate:
    if row.accepted:
        require(
            RecordId(hashlib.sha256(row.wire).digest()) == row.identity,
            Code.INTEGRITY,
            "accepted record identity differs",
        )
        signed = accepted_envelope(row.wire)
        require(
            signed.encode() == row.wire, Code.NONCANONICAL, "accepted envelope bytes"
        )
        require(
            (signed.intent.review_context is not None) == reviewed,
            Code.UNSUPPORTED,
            "accepted record review profile differs",
        )
        if isinstance(signed, SignedReconciliation):
            require(
                len(signed.intent.heads) >= 2,
                Code.INTEGRITY,
                "local selection receipts are not accepted history facts",
            )
            return AcceptedRecord(signed, signed.intent.heads, (), signed.intent.result)
        selected = (
            (signed.intent.selected,)
            if isinstance(signed, SignedAcceptance)
            else signed.intent.selected
        )
        return AcceptedRecord(
            signed, (signed.intent.parent.record,), selected, signed.intent.result
        )
    candidate = SignedCandidate.decode(row.wire)
    require(
        candidate.identity == row.identity and candidate.encode() == row.wire,
        Code.INTEGRITY,
        "candidate record identity or bytes differ",
    )
    return candidate


Parsed = AcceptedRecord | SignedCandidate


def dependencies(record: Parsed) -> tuple[tuple[RecordId, bool], ...]:
    if isinstance(record, AcceptedRecord):
        return (
            *((item, True) for item in record.parents),
            *((item, False) for item in record.selected),
        )
    intent = record.intent
    basis = (intent.basis.record, intent.basis.kind is BasisKind.ACCEPTED)
    return (basis,) if intent.previous is None else (basis, (intent.previous, False))


def verify_reviewed_contributors(
    selected: tuple[SignedCandidate, ...], candidates: dict[RecordId, SignedCandidate]
) -> None:
    """Every newly incorporated contributor must be excluded from approval."""
    authors = {item.intent.author for item in selected}
    pending = [item.identity for item in selected]
    seen: set[RecordId] = set()
    while pending:
        identity = pending.pop()
        if identity in seen:
            continue
        item = candidates[identity]
        require(
            item.intent.author in authors,
            Code.INTEGRITY,
            "reviewed composition includes a contributor outside the selected authors",
        )
        seen.add(identity)
        pending.extend(
            ancestor for ancestor, accepted in dependencies(item) if not accepted
        )


def walk(
    genesis: VerifiedBasis,
    heads: tuple[RecordId, ...],
    lookup: Callable[[RecordId, bool], HistoryControl],
    *,
    incremental: bool = False,
    reviewed: bool = False,
    selected: tuple[RecordId, ...] = (),
) -> tuple[tuple[HistoryControl, Parsed], ...]:
    """Return exact dependencies before dependents, with a bounded DFS."""
    seen = {genesis.record: True}
    active: dict[RecordId, tuple[HistoryControl, Parsed]] = {}
    result = []
    size = 0
    stack = [(identity, False, False) for identity in reversed(selected)]
    stack.extend((head, True, False) for head in reversed(heads))
    while stack:
        identity, accepted, leaving = stack.pop()
        if leaving:
            seen[identity] = accepted
            result.append(active.pop(identity))
            continue
        if identity in seen:
            require(
                seen[identity] == accepted,
                Code.INTEGRITY,
                "accepted history role differs",
            )
            continue
        require(identity not in active, Code.INTEGRITY, "cyclic accepted history")
        require(
            len(seen) + len(active)
            <= (MAX_INCREMENTAL_CONTROLS if incremental else MAX_CONTROLS),
            Code.RESOURCE_LIMIT,
            "accepted record budget",
        )
        row = lookup(identity, accepted)
        require(
            (row.identity, row.accepted) == (identity, accepted),
            Code.INTEGRITY,
            "history dependency role differs",
        )
        size += len(row.wire)
        require(
            size <= (MAX_INCREMENTAL_METADATA if incremental else MAX_CONTROL_BYTES),
            Code.RESOURCE_LIMIT,
            "accepted control byte budget",
        )
        parsed = parse_control(row, reviewed=reviewed)
        active[identity] = (row, parsed)
        stack.append((identity, accepted, True))
        stack.extend((dep, kind, False) for dep, kind in reversed(dependencies(parsed)))
    return tuple(result)


def record_state(record: Parsed) -> SnapshotId:
    return record.state if isinstance(record, AcceptedRecord) else record.intent.state


def verify_incremental_content(
    graph: "HistoryGraph",
    read: Resolver,
    retain: Callable[[StoredObjectId, bytes], None],
    *,
    prefetch: Callable[[Iterable[StoredObjectId]], None] | None = None,
) -> None:
    """Walk verified State references and retain each addressed object once."""
    seen: set[StoredObjectId] = set()
    total = visits = paths = 0
    recent: OrderedDict[StoredObjectId, bytes] = OrderedDict()
    recent_bytes = 0

    def cached(identity: StoredObjectId) -> bytes | None:
        nonlocal recent_bytes, total
        if identity in recent:
            recent.move_to_end(identity)
            return recent[identity]
        raw = read(identity)
        if raw is not None and identity not in seen:
            total += len(raw)
            require(
                len(seen) < MAX_INCREMENTAL_OBJECTS and total <= MAX_INCREMENTAL_BYTES,
                Code.RESOURCE_LIMIT,
                "incremental history object closure budget",
            )
            codec.unpack(raw, identity)
            retain(identity, raw)
            seen.add(identity)
        if raw is not None and len(raw) <= 256 * 1024:
            recent[identity] = raw
            recent_bytes += len(raw)
            # Keep the frame-byte budget while retaining more small frames.
            while len(recent) > 4096 or recent_bytes > 4 * 1024 * 1024:
                _, evicted = recent.popitem(last=False)
                recent_bytes -= len(evicted)
        return raw

    def bounded(identity: StoredObjectId) -> bytes | None:
        nonlocal visits
        visits += 1
        require(
            visits <= 4 * 1024 * 1024,
            Code.RESOURCE_LIMIT,
            "incremental history object walk budget",
        )
        return cached(identity)

    def read_ahead(identities: Iterable[StoredObjectId]) -> None:
        assert prefetch is not None
        prefetch(identity for identity in identities if identity not in seen)

    verify = content.Verifier(
        bounded,
        limits=content.Limits(entries=_MAX_HISTORY_PATHS),
        _prefetch=read_ahead if prefetch is not None else None,
    )
    states = dict.fromkeys(
        (graph.genesis.state, *(record_state(item) for _, item in graph.records))
    )
    for state in states:
        paths += len(verify.snapshot(state, max_file_bytes=0))
        require(
            paths <= _MAX_INCREMENTAL_PATH_WORK,
            Code.RESOURCE_LIMIT,
            "incremental history path budget",
        )


def freeze_history_objects(
    genesis: SnapshotId,
    states: Iterable[SnapshotId],
    read: Resolver,
) -> SnapshotPacket:
    objects: dict[StoredObjectId, bytes] = {}
    total = 0
    visits = 0

    def bounded(identity: StoredObjectId) -> bytes | None:
        nonlocal total, visits
        visits += 1
        require(
            visits <= 262144,
            Code.RESOURCE_LIMIT,
            "history object verification work budget",
        )
        if identity in objects:
            return objects[identity]
        raw = read(identity)
        if raw is not None:
            total += len(raw)
            require(
                len(objects) < _MAX_OBJECTS and total <= _MAX_BYTES,
                Code.RESOURCE_LIMIT,
                "history object closure budget",
            )
            objects[identity] = raw
        return raw

    verify = content.Verifier(
        bounded, limits=content.Limits(entries=_MAX_HISTORY_PATHS)
    )
    paths = 0
    for state in dict.fromkeys((genesis, *states)):
        paths += len(verify.snapshot(state, max_file_bytes=0))
        require(
            paths <= _MAX_HISTORY_PATHS,
            Code.RESOURCE_LIMIT,
            "history snapshot path budget",
        )
    return SnapshotPacket(
        genesis, tuple(sorted(objects.items(), key=lambda pair: pair[0].raw))
    )


@dataclass(frozen=True)
class HistoryGraph:
    genesis: VerifiedBasis
    records: tuple[tuple[HistoryControl, Parsed], ...]

    @property
    def accepted(self) -> dict[RecordId, SnapshotId]:
        return {self.genesis.record: self.genesis.state} | {
            row.identity: record.state
            for row, record in self.records
            if isinstance(record, AcceptedRecord)
        }

    @property
    def heads(self) -> tuple[RecordId, ...]:
        parents = {
            parent
            for _, record in self.records
            if isinstance(record, AcceptedRecord)
            for parent in record.parents
        }
        return ordered(self.accepted.keys() - parents)

    def verify_records(
        self, trust: AuthorityBundle, read: Resolver, *, incremental: bool = False
    ) -> None:
        repo = self.genesis.repository
        states = {self.genesis.record: self.genesis.state}
        candidates: dict[RecordId, SignedCandidate] = {}
        verifier = content.Verifier(
            read, limits=content.Limits(entries=_MAX_HISTORY_PATHS)
        )
        structures: dict[SnapshotId, dict[Path, content.Entry]] = {}
        paths = 0

        @lru_cache(maxsize=2)
        def incremental_structure(identity: SnapshotId) -> dict[Path, content.Entry]:
            nonlocal paths
            snapshot = verifier.snapshot_structure(identity)
            paths += len(snapshot)
            require(
                paths <= 2 * _MAX_INCREMENTAL_PATH_WORK,
                Code.RESOURCE_LIMIT,
                "incremental history structure budget",
            )
            return snapshot

        def structure(identity: SnapshotId) -> dict[Path, content.Entry]:
            nonlocal paths
            if incremental:
                return incremental_structure(identity)
            if identity not in structures:
                snapshot = verifier.snapshot_structure(identity)
                paths += len(snapshot)
                require(
                    paths <= _MAX_HISTORY_PATHS,
                    Code.RESOURCE_LIMIT,
                    "history snapshot path budget",
                )
                structures[identity] = snapshot
            return structures[identity]

        for row, record in self.records:
            if isinstance(record, SignedCandidate):
                intent = record.intent
                require(
                    intent.repository == repo
                    and states[intent.basis.record] == intent.basis.state,
                    Code.INTEGRITY,
                    "history candidate basis differs",
                )
                if intent.previous is not None:
                    require(
                        candidates[intent.previous].intent.topic == intent.topic,
                        Code.INTEGRITY,
                        "history predecessor Topic differs",
                    )
                key = trust.historical_key(
                    intent.epoch, intent.author, Permission.PUBLISH
                )
                verify_ed25519(key, intent.signing_bytes(), record.signature)
                require(
                    changed_scope(
                        structure(intent.basis.state), structure(intent.state)
                    )
                    == intent.scope,
                    Code.INTEGRITY,
                    "history candidate has false scope",
                )
                candidates[row.identity] = record
            else:
                signed = record.signed
                statement = signed.intent
                trust.historical_key(
                    statement.epoch, statement.author, Permission.BRANCH
                )
                key = trust.historical_key(
                    statement.epoch, statement.author, Permission.ACCEPT
                )
                verify_ed25519(key, statement.signing_bytes(), signed.signature)
                if isinstance(statement, ReconcileIntent):
                    require(
                        statement.repository == repo,
                        Code.INTEGRITY,
                        "reconciliation repository differs",
                    )
                else:
                    parent = statement.parent
                    require(
                        parent.repository == repo
                        and states[parent.record] == parent.state,
                        Code.INTEGRITY,
                        "history acceptance has a false parent or selection",
                    )
                    if isinstance(signed, SignedAcceptance):
                        require(
                            candidates[record.selected[0]].intent.basis == parent
                            and candidates[record.selected[0]].intent.state
                            == record.state,
                            Code.INTEGRITY,
                            "direct accepted result differs",
                        )
                    else:
                        choices = tuple(candidates[item] for item in record.selected)
                        require(
                            len({choice.intent.topic for choice in choices})
                            == len(choices),
                            Code.INTEGRITY,
                            "history composition requires independent Topics",
                        )
                        if statement.review_context is not None:
                            verify_reviewed_contributors(choices, candidates)
            states[row.identity] = record_state(record)

        if any(
            isinstance(record, AcceptedRecord)
            and not isinstance(record.signed, SignedAcceptance)
            for _, record in self.records
        ):
            # Normalize verified graph inputs once, deriving any historical conflict choices.
            facts = self.facts(read)
            for head in self.heads:
                result = normalize(facts, (head,), (), limits=LIMITS)
                require(
                    result.status == "Ready",
                    Code.INTEGRITY,
                    f"false or unqualified accepted result ({result.status}: {result.reason})",
                )

    def facts(self, read: Resolver) -> tuple[Fact, ...]:
        load = tree_reader(read, reuse_state=True)
        facts = list(baseline_facts(self.genesis, load(self.genesis.state)))
        for row, record in self.records:
            tree = load(record_state(record))
            if isinstance(record, SignedCandidate):
                intent = record.intent
                facts.append(
                    Fact(
                        row.identity,
                        "candidate",
                        tree,
                        basis=intent.basis.record,
                        predecessor=intent.previous,
                        scope=intent.scope,
                        change=intent.topic.raw,
                    )
                )
            else:
                resolutions: tuple[Resolution, ...] = ()
                if (
                    isinstance(record.signed, SignedReconciliation)
                    and record.signed.intent.choices
                ):
                    resolutions = _resolutions(
                        tuple(facts), record.parents, record.signed.intent.choices
                    )
                elif (
                    isinstance(record.signed, SignedComposition)
                    and record.signed.intent.choices
                ):
                    resolved = record.signed.intent
                    preview = normalize(
                        facts, record.parents, record.selected, limits=LIMITS
                    )
                    choices, resolutions = selection_resolutions(
                        preview, resolved.parent.record, resolved.choice_requests()
                    )
                    require(
                        choices == resolved.choices,
                        Code.INTEGRITY,
                        "accepted proposal choice context differs",
                    )
                facts.append(
                    Fact(
                        row.identity,
                        "accepted",
                        tree,
                        parents=record.parents,
                        selected=record.selected,
                        resolutions=resolutions,
                    )
                )
        return tuple(facts)


def _resolutions(
    facts: tuple[Fact, ...],
    heads: tuple[RecordId, ...],
    choices: tuple[HeadChoice, ...],
) -> tuple[Resolution, ...]:
    preview = normalize(facts, heads, (), limits=LIMITS, reconcile=True)
    contexts = {context.path: context for context in preview.conflicts}
    resolutions = []
    for choice in choices:
        context = contexts.get(choice.path)
        require(
            context is not None
            and context_id(context) == choice.context
            and choice.head in heads,
            Code.INTEGRITY,
            "reconciliation choice context differs",
        )
        assert context is not None
        resolutions.append(Resolution(context, choose=choice.head))
    return tuple(resolutions)


def resolve_history(
    graph: HistoryGraph,
    read: Resolver,
    choices: tuple[HeadChoice, ...],
    *,
    loaded_facts: tuple[Fact, ...] | None = None,
) -> tuple[Result, SnapshotId | None, dict[StoredObjectId, bytes]]:
    require(
        len(choices) <= MAX_CHOICES, Code.RESOURCE_LIMIT, "reconciliation choice budget"
    )
    heads = graph.heads
    if len(heads) == 1:
        require(not choices, Code.INVALID_CONTENT, "sole verified head has no choices")
        return Result("Ready"), graph.accepted[heads[0]], {}
    facts = graph.facts(read) if loaded_facts is None else loaded_facts
    resolutions = _resolutions(facts, heads, choices) if choices else ()
    result = normalize(
        facts,
        heads,
        (),
        limits=LIMITS,
        reconcile=True,
        resolutions=resolutions,
        expected_heads=heads,
        current_heads=heads,
    )
    if result.tree is None:
        return result, None, {}
    state, objects = write_tree(result.tree)
    return result, state, objects


def verify_header(
    offer: HistoryHeader,
    *,
    repository: RepositoryId,
    root: bytes,
    current: RecordId,
    epoch: EpochId,
    incremental: bool = False,
    policy: RecordId | None = None,
    retained: Callable[[RecordId, bool], HistoryControl | None] | None = None,
) -> tuple[HistoryGraph, AuthorityBundle]:
    checkpoint = offer.checkpoint
    require(
        checkpoint.policy == policy
        and (offer.governance is not None) == (policy is not None),
        Code.INTEGRITY,
        "history governance differs from pinned policy",
    )
    bound_metadata(offer.authority, offer.controls, incremental=incremental)
    require(
        checkpoint.genesis.repository == repository
        and checkpoint.current == current
        and checkpoint.epoch == epoch,
        Code.INTEGRITY,
        "history checkpoint differs from pinned repository, head or epoch",
    )
    trust = verify_authority_bundle(
        repository=repository, trusted_root=root, records=offer.authority
    )
    signer = trust.admission_key(epoch, checkpoint.author, Permission.BRANCH)
    verify_ed25519(signer, checkpoint.signing_bytes(), offer.signature)
    addressed = isinstance(offer, AddressedHistoryHeader)
    if addressed:
        require(
            incremental and not offer.controls,
            Code.NONCANONICAL,
            "addressed history requires an empty inline control inventory",
        )
    by_id = {row.identity: row for row in offer.controls}
    require(
        ordered(by_id) == tuple(row.identity for row in offer.controls),
        Code.NONCANONICAL,
        "history control order or duplicate",
    )

    def lookup(identity: RecordId, accepted: bool) -> HistoryControl:
        if isinstance(offer, AddressedHistoryHeader):
            local = None if retained is None else retained(identity, accepted)
            if local is not None:
                return local
            return HistoryControl(identity, accepted, offer.fetch_control(identity))
        if identity not in by_id:
            raise ContentError(Code.UNAVAILABLE, "missing exact history dependency")
        return by_id[identity]

    graph = HistoryGraph(
        checkpoint.genesis,
        walk(
            checkpoint.genesis,
            checkpoint.heads,
            lookup,
            incremental=incremental,
            reviewed=policy is not None,
        ),
    )
    require(
        (addressed or len(graph.records) == len(by_id))
        and graph.heads == checkpoint.heads
        and current in graph.accepted,
        Code.INTEGRITY,
        "history closure or advertised heads differ",
    )
    if addressed:
        bound_metadata(
            offer.authority, tuple(row for row, _ in graph.records), incremental=True
        )
    return graph, trust


def verify_offer(
    offer: HistoryOffer,
    *,
    repository: RepositoryId,
    root: bytes,
    current: RecordId,
    epoch: EpochId,
) -> HistoryGraph:
    graph, trust = verify_header(
        offer, repository=repository, root=root, current=current, epoch=epoch
    )
    require(
        offer.packet.state == graph.genesis.state,
        Code.INTEGRITY,
        "history packet genesis State differs",
    )
    require(
        len(offer.packet.objects) <= _MAX_OBJECTS,
        Code.RESOURCE_LIMIT,
        "history object count",
    )
    read = dict(offer.packet.objects)
    packet = freeze_history_objects(
        graph.genesis.state,
        (record_state(record) for _, record in graph.records),
        read.get,
    )
    require(offer.packet == packet, Code.INTEGRITY, "history object closure differs")
    graph.verify_records(trust, read.get)
    return graph
