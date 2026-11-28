"""Bind ignore-aware restore to exact retained rule files and observed paths."""

from collections.abc import Callable, Iterator
from itertools import chain

from . import content
from . import observation as obs
from .errors import Code, ContentError, require
from .identities import SnapshotId
from .ignore_rules import (
    IgnoreBudget,
    IgnoreRule,
    IgnoreSyntax,
    parse_rules,
    winner,
)
from .restore_stage import ActionPath, StageState


def retained_rules(
    snapshot: SnapshotId, resolve: obs.Resolver, *, include_inert: bool = False
) -> obs.FixedRules | None:
    verifier = content.Verifier(resolve)
    rules: obs.FixedRules = {}
    bytes_read = 0
    for path, row in verifier.snapshot_structure(snapshot).items():
        if path[-1] != obs._IGNORE:
            continue
        require(
            row.content is not None
            and row.mode in (content.Mode.REGULAR, content.Mode.EXECUTABLE),
            Code.INVALID_CONTENT,
            "restore requires a bounded regular ignore file",
        )
        assert row.content is not None
        data = verifier.content(row.content, max_bytes=65536).data
        require(data is not None, Code.RESOURCE_LIMIT, "restore ignore file byte limit")
        assert data is not None
        bytes_read += len(data)
        require(
            bytes_read <= 2 * 1024 * 1024,
            Code.RESOURCE_LIMIT,
            "restore rule inventory byte limit",
        )
        rules[path[:-1]] = data
    return (
        rules
        if include_inert or any(not obs._inert_ignore(body) for body in rules.values())
        else None
    )


def check_fixed_scope(
    rules: obs.FixedRules | None,
    paths: tuple[ActionPath, ...],
    target: StageState,
    *,
    before_rules: obs.FixedRules | None = None,
    revealed: frozenset[obs.RawPath] = frozenset(),
) -> None:
    if rules is None:
        return
    require(
        before_rules is None or before_rules.keys() == rules.keys(),
        Code.INTEGRITY,
        "restore changes the ignore rule inventory",
    )
    visible = _visibility(rules)
    roots = {action.path for action in paths}
    rule_exchanges = {
        action.path
        for action in paths
        if before_rules is not None
        and action.path[-1] == obs._IGNORE
        and rules.get(action.path[:-1]) != before_rules.get(action.path[:-1])
        and action.before is not None
        and action.after is not None
        and action.before.mode in (content.Mode.REGULAR, content.Mode.EXECUTABLE)
        and action.after.mode in (content.Mode.REGULAR, content.Mode.EXECUTABLE)
    }
    protected_moves = roots - rule_exchanges
    require(
        not any(
            (*base, obs._IGNORE)[:width] in protected_moves
            for base in rules
            for width in range(1, len(base) + 2)
        ),
        Code.INVALID_CONTENT,
        "restore cannot move retained ignore rules",
    )

    def check(path: obs.RawPath, directory: bool) -> None:
        require(
            visible(path, directory),
            Code.INVALID_CONTENT,
            "restore action intersects an ignored path",
        )

    for action in paths:
        if action.before is not None:
            check(action.path, action.before.mode == 3)
    for path, entry in target.entries.items():
        if any(path[:width] in roots for width in range(1, len(path) + 1)):
            check(path, entry.mode == 3)
    if before_rules is not None:
        budget = IgnoreBudget()
        for program in chain(
            (before_rules,), _intermediate(before_rules, rules, paths)
        ):
            visible = _visibility(program, budget=budget)
            for path, entry in target.entries.items():
                require(
                    visible(path, entry.mode == 3) or path in revealed,
                    Code.INTEGRITY,
                    "retained restore rules changed visibility of the target",
                )


def _intermediate(
    before: obs.FixedRules,
    after: obs.FixedRules,
    paths: tuple[ActionPath, ...],
) -> Iterator[obs.FixedRules]:
    exchanges = [
        action.path[:-1]
        for action in paths
        if action.path[-1] == obs._IGNORE
        and before.get(action.path[:-1]) != after.get(action.path[:-1])
    ]
    program = before.copy()
    for base in exchanges[:-1]:
        program[base] = after[base]
        yield program


def _visibility(
    raw: obs.FixedRules, *, budget: IgnoreBudget | None = None
) -> Callable[[obs.RawPath, bool], bool]:
    try:
        compiled = {base: parse_rules(base, body) for base, body in raw.items()}
    except IgnoreSyntax as error:
        raise ContentError(
            Code.INVALID_CONTENT, f"retained restore rule line {error.line}: {error}"
        ) from error
    work = IgnoreBudget() if budget is None else budget

    def visible(path: obs.RawPath, directory: bool) -> bool:
        inherited: tuple[IgnoreRule, ...] = ()
        for depth in range(len(path)):
            inherited += compiled.get(path[:depth], ())
            rule = winner(
                inherited, path[: depth + 1], directory or depth < len(path) - 1, work
            )
            if rule is not None and not rule.include:
                return False
        return True

    return visible


def hidden_leaves(
    working: SnapshotId,
    resolve: obs.Resolver,
    before: obs.FixedRules | None,
    after: obs.FixedRules | None,
) -> frozenset[obs.RawPath]:
    if (
        before is None
        or after is None
        or before == after
        or before.keys() != after.keys()
    ):
        return frozenset()
    visible = _visibility(after)
    return frozenset(
        path
        for path, entry in content.Verifier(resolve).snapshot_structure(working).items()
        if entry.content is not None and not visible(path, False)
    )


def check_rule_visibility(
    before: obs.FixedRules | None,
    after: obs.FixedRules | None,
    evidence: obs.ObservationEvidence,
    *,
    paths: tuple[ActionPath, ...] = (),
    hidden: frozenset[obs.RawPath] = frozenset(),
    revealed: frozenset[obs.RawPath] = frozenset(),
) -> None:
    if before == after:
        return
    require(
        before is not None and after is not None and before.keys() == after.keys(),
        Code.INTEGRITY,
        "retained restore rules changed inventory",
    )
    assert before is not None and after is not None
    budget = IgnoreBudget()
    original = _visibility(before, budget=budget)
    for entry in evidence.entries:
        require(
            original(entry.path, entry.byte_digest is None)
            or (entry.byte_digest is not None and entry.path in revealed),
            Code.INTEGRITY,
            "retained restore rules changed visibility of a working entry",
        )
    for program in chain(_intermediate(before, after, paths), (after,)):
        visible = _visibility(program, budget=budget)
        for entry in evidence.entries:
            directory = entry.byte_digest is None
            require(
                visible(entry.path, directory)
                or (not directory and entry.path in hidden),
                Code.INTEGRITY,
                "retained restore rules changed visibility of a working entry",
            )
        for path in evidence.omitted:
            if path[-1] in obs._RESERVED:
                continue
            allowed = path in hidden
            require(
                all(
                    was == will or (allowed and was and not will)
                    for directory in (False, True)
                    for was, will in (
                        (original(path, directory), visible(path, directory)),
                    )
                ),
                Code.INTEGRITY,
                "retained restore rules changed visibility of an ignored entry",
            )


def check_fixed_preimage(
    rules: obs.FixedRules | None,
    paths: tuple[ActionPath, ...],
    evidence: obs.ObservationEvidence,
) -> None:
    if rules is None:
        return
    moving = {
        action.path
        for action in paths
        if action.before is not None and action.before.mode == 3
    }
    require(
        not any(
            omitted[:width] in moving
            for omitted in evidence.omitted
            for width in range(1, len(omitted) + 1)
        ),
        Code.INVALID_CONTENT,
        "restore directory contains ignored native entries",
    )
