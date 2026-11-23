"""Bind ignore-aware restore to exact retained rule files and leaf paths."""

from . import content
from . import observation as obs
from .errors import Code, require
from .identities import SnapshotId
from .ignore_rules import IgnoreBudget, IgnoreRule, parse_rules, winner
from .restore_stage import ActionPath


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
    rules: obs.FixedRules | None, paths: tuple[ActionPath, ...]
) -> None:
    if rules is None:
        return
    compiled = {path: parse_rules(path, body) for path, body in rules.items()}
    budget = IgnoreBudget()
    for action in paths:
        path = action.path
        require(
            all(
                entry is None or entry.mode != 3
                for entry in (action.before, action.after)
            )
            and path[-1] != obs._IGNORE,
            Code.INVALID_CONTENT,
            "active ignore rules restrict in-place restore to leaf actions",
        )
        inherited: tuple[IgnoreRule, ...] = ()
        for depth in range(len(path)):
            inherited += compiled.get(path[:depth], ())
            rule = winner(inherited, path[: depth + 1], depth < len(path) - 1, budget)
            require(
                rule is None or rule.include,
                Code.INVALID_CONTENT,
                "restore action intersects an ignored path",
            )
