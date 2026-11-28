"""Bind ignore-aware restore to exact retained rule files and observed paths."""

from . import content
from . import observation as obs
from .errors import Code, ContentError, require
from .identities import SnapshotId
from .ignore_rules import (
    IgnoreBudget,
    IgnoreRule,
    IgnoreSyntax,
    parse_rules,
    same_program,
    winner,
)
from .restore_stage import ActionPath, StageState


def retained_rules(
    snapshot: SnapshotId, resolve: obs.Resolver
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
        rules if any(not obs._inert_ignore(body) for body in rules.values()) else None
    )


def check_fixed_scope(
    rules: obs.FixedRules | None,
    paths: tuple[ActionPath, ...],
    target: StageState,
    *,
    before_rules: obs.FixedRules | None = None,
) -> None:
    if rules is None:
        return
    try:
        compiled = {path: parse_rules(path, body) for path, body in rules.items()}
        require(
            before_rules is None
            or (
                before_rules.keys() == rules.keys()
                and all(
                    same_program(base, before_rules[base], body)
                    for base, body in rules.items()
                )
            ),
            Code.INTEGRITY,
            "restore changes ignore visibility",
        )
    except IgnoreSyntax as error:
        raise ContentError(
            Code.INVALID_CONTENT, f"retained restore rule line {error.line}: {error}"
        ) from error
    budget = IgnoreBudget()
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
        inherited: tuple[IgnoreRule, ...] = ()
        for depth in range(len(path)):
            inherited += compiled.get(path[:depth], ())
            rule = winner(
                inherited, path[: depth + 1], directory or depth < len(path) - 1, budget
            )
            require(
                rule is None or rule.include,
                Code.INVALID_CONTENT,
                "restore action intersects an ignored path",
            )

    for action in paths:
        if action.before is not None:
            check(action.path, action.before.mode == 3)
    for path, entry in target.entries.items():
        if any(path[:width] in roots for width in range(1, len(path) + 1)):
            check(path, entry.mode == 3)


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
