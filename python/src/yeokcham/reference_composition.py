"""Compose exact independent candidates in the local reference workflow."""

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from . import content
from .candidate_reference import BasisKind, SignedCandidate, VerifiedBasis
from .composition import Node, Path, Tree
from .errors import Code, require
from .identities import RecordId, SnapshotId, StoredObjectId
from .normalization import Fact, Resolution, Result, normalize
from .normalization_budget import Limits
from .public_projection import _assemble
from .reference_conflict import MAX_CHOICES, ProposalChoice, context_id

LIMITS = Limits()


@dataclass(frozen=True)
class SelectionPreview:
    parent: VerifiedBasis
    selected: tuple[RecordId, ...]
    normalized: Result
    state: SnapshotId | None = None
    changes: tuple[Path, ...] = ()
    signing_keys: tuple[tuple[RecordId, bytes], ...] = ()
    conflict_lines: tuple[tuple[RecordId, Path, str], ...] = ()
    choices: tuple[ProposalChoice, ...] = ()


def exact_selection(selected: tuple[RecordId, ...]) -> tuple[RecordId, ...]:
    require(
        1 <= len(selected) <= LIMITS.selected,
        Code.RESOURCE_LIMIT,
        "reference selection size",
    )
    require(
        all(type(item) is RecordId for item in selected)
        and len(set(selected)) == len(selected),
        Code.INVALID_CONTENT,
        "selection requires distinct exact record IDs",
    )
    return tuple(sorted(selected, key=lambda item: item.raw))


def tree_reader(
    read: Callable[[StoredObjectId], bytes | None],
    *,
    reuse_state: bool = False,
) -> Callable[[SnapshotId], Tree]:
    verifier = content.Verifier(
        read,
        limits=content.Limits(
            depth=LIMITS.path_depth, entries=LIMITS.paths, path_bytes=LIMITS.path_bytes
        ),
    )
    remaining = LIMITS.retained_request
    known: dict[SnapshotId, Tree] = {}

    def load(identity: SnapshotId) -> Tree:
        nonlocal remaining
        if reuse_state and identity in known:
            return known[identity]
        entries = verifier.snapshot(
            identity,
            max_file_bytes=LIMITS.retained_path,
            max_source_bytes=remaining,
        )
        nodes = []
        for path, entry in sorted(entries.items()):
            if entry.kind == "directory":
                nodes.append((path, Node()))
            else:
                require(
                    entry.data is not None,
                    Code.RESOURCE_LIMIT,
                    "reference selection file byte budget",
                )
                assert entry.data is not None
                remaining -= len(entry.data)
                nodes.append((path, Node(entry.mode, entry.data)))
        tree = tuple(nodes)
        if reuse_state:
            known[identity] = tree
        return tree

    return load


def baseline_facts(parent: VerifiedBasis, baseline: Tree) -> tuple[Fact, ...]:
    def anchor(role: bytes) -> RecordId:
        domain = b"yeokcham/reference/selection-anchor/v2\0"
        return RecordId(
            hashlib.sha256(
                domain + role + parent.record.raw + parent.state.raw
            ).digest()
        )

    # The reference profile can seed a nonempty State. Express that agreed
    # common base as local facts so the regular frontier engine verifies it.
    # The two synthetic IDs never enter an acceptance envelope or the ledger.
    empty, seed = anchor(b"empty"), anchor(b"seed")
    return (
        Fact(empty, "genesis", ()),
        Fact(
            seed,
            "candidate",
            baseline,
            empty,
            scope=tuple(path for path, _ in baseline if len(path) == 1),
        ),
        Fact(parent.record, "accepted", baseline, parents=(empty,), selected=(seed,)),
    )


def compose_selection(
    parent: VerifiedBasis,
    candidates: tuple[SignedCandidate, ...],
    read: Callable[[StoredObjectId], bytes | None],
) -> tuple[SelectionPreview, dict[StoredObjectId, bytes]]:
    """Read only reachable States of the exact, independently admitted inputs."""
    selected = exact_selection(tuple(candidate.identity for candidate in candidates))
    if not directly_based(parent, candidates):
        basis = candidates[0].intent.basis
        reason = "select independent Topics directly based on the current State"
        if (
            len(candidates) == 1
            and basis.kind is BasisKind.ACCEPTED
            and basis != parent
        ):
            reason = "This proposal uses a different base. Ask the publisher to carry it forward."
        return SelectionPreview(
            parent,
            selected,
            Result("ChoiceRequired", reason=reason),
        ), {}
    load = tree_reader(read)
    baseline = load(parent.state)
    facts = list(baseline_facts(parent, baseline))
    facts.extend(
        Fact(
            candidate.identity,
            "candidate",
            load(candidate.intent.state),
            parent.record,
            scope=candidate.intent.scope,
            change=candidate.intent.topic.raw,
        )
        for candidate in candidates
    )
    result = normalize(facts, (parent.record,), selected, limits=LIMITS)
    return finish_selection(parent, selected, baseline, result, facts)


def distinct_topics(candidates: tuple[SignedCandidate, ...]) -> bool:
    return len({candidate.intent.topic for candidate in candidates}) == len(candidates)


def directly_based(
    parent: VerifiedBasis, candidates: tuple[SignedCandidate, ...]
) -> bool:
    return distinct_topics(candidates) and all(
        item.intent.basis == parent and item.intent.previous is None
        for item in candidates
    )


def finish_selection(
    parent: VerifiedBasis,
    selected: tuple[RecordId, ...],
    baseline: Tree,
    result: Result,
    facts: Sequence[Fact],
) -> tuple[SelectionPreview, dict[StoredObjectId, bytes]]:
    if result.tree is None:
        return SelectionPreview(
            parent,
            selected,
            result,
            conflict_lines=_short_conflict_lines(baseline, result, facts, selected),
        ), {}

    state, objects = write_tree(result.tree)
    base = dict(baseline)
    final = dict(result.tree)
    changed = tuple(
        path
        for path in sorted(base.keys() | final.keys())
        if base.get(path) != final.get(path)
    )
    return SelectionPreview(parent, selected, result, state, changed), objects


def selection_resolutions(
    result: Result,
    parent: RecordId,
    choices: tuple[tuple[Path, RecordId], ...],
) -> tuple[tuple[ProposalChoice, ...], tuple[Resolution, ...]]:
    require(
        len(choices) <= MAX_CHOICES
        and len({path for path, _ in choices}) == len(choices),
        Code.INVALID_CONTENT,
        "duplicate or over-budget proposal choices",
    )
    contexts = {context.path: context for context in result.conflicts}
    exact = []
    resolutions = []
    for path, record in sorted(choices):
        context = contexts.get(path)
        require(
            context is not None and record in context.selected,
            Code.INVALID_CONTENT,
            "choice must name an exact conflict path and a selected proposal",
        )
        assert context is not None
        sources = dict(context.sources)
        require(
            sources[record] != sources[parent],
            Code.INVALID_CONTENT,
            "chosen proposal has no variant at the conflict path",
        )
        exact.append(ProposalChoice(path, record, context_id(context)))
        resolutions.append(Resolution(context, choose=record))
    return tuple(exact), tuple(resolutions)


def _short_conflict_lines(
    baseline: Tree,
    result: Result,
    facts: Sequence[Fact],
    selected: tuple[RecordId, ...],
) -> tuple[tuple[RecordId, Path, str], ...]:
    # Preview small text alternatives without reading additional objects or
    # increasing the amount of work allowed for a merge.
    paths = {conflict.path for conflict in result.conflicts[:8]}
    if result.budget is not None and result.budget.path is not None:
        paths.add(result.budget.path)
    if not paths:
        return ()
    original = {path: node for path, node in baseline if path in paths}
    chosen = set(selected)
    lines = []
    for fact in facts:
        if fact.identity not in chosen:
            continue
        for path, node in fact.tree:
            if (
                path not in paths
                or node.mode is not content.Mode.REGULAR
                or len(node.data) > 160
                or node == original.get(path)
            ):
                continue
            try:
                line = node.data.removesuffix(b"\n").decode("utf-8")
            except UnicodeDecodeError:
                continue
            if line.isprintable():
                lines.append((fact.identity, path, line))
    return tuple(sorted(lines, key=lambda item: (item[0].raw, item[1])))


def write_tree(tree: Tree) -> tuple[SnapshotId, dict[StoredObjectId, bytes]]:
    objects: dict[StoredObjectId, bytes] = {}
    entries: dict[Path, content.Entry] = {}
    for path, node in tree:
        if node.mode is None:
            entries[path] = content.Entry("directory")
        else:
            ref = content.write_content(
                (node.data,), objects.__setitem__, expected_size=len(node.data)
            )
            entries[path] = content.Entry("file", node.mode, content=ref)
    state, trees = _assemble(entries)
    objects.update(trees)
    return state, objects
