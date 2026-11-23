"""Allow only leaf exchanges under one unchanged, retained root ignore file."""

from . import content
from . import observation as obs
from .errors import Code, require
from .identities import SnapshotId
from .restore_stage import ActionPath


def active_root_rules(snapshot: SnapshotId, resolve: obs.Resolver) -> bytes | None:
    verifier = content.Verifier(resolve)
    row = verifier.snapshot_structure(snapshot).get((obs._IGNORE,))
    if row is None or row.mode not in (content.Mode.REGULAR, content.Mode.EXECUTABLE):
        return None
    assert row.content is not None
    rules = verifier.content(row.content, max_bytes=65536).data
    return rules if rules is not None and not obs._inert_ignore(rules) else None


def check_fixed_scope(rules: bytes | None, paths: tuple[ActionPath, ...]) -> None:
    if rules is None:
        return
    require(
        all(
            action.before is not None
            and action.after is not None
            and action.before.mode != 3
            and action.after.mode != 3
            and action.path[-1] != obs._IGNORE
            for action in paths
        ),
        Code.INVALID_CONTENT,
        "active root ignore rules restrict in-place restore to existing file exchanges",
    )
