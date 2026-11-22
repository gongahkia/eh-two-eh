"""Canonical Materialized proof and retained State root."""

from dataclasses import dataclass

from . import codec, content
from .errors import Code, require
from .identities import ContentId, SnapshotId, StoredObjectId, TreeId
from .observation import DEFAULT_LIMITS
from .restore_apply_control import RestoreAction
from .restore_operation_progress import MAX_SERIAL, RestoreOperationId
from .restore_recovery_control import RecoveryIntentId
from .restore_staged_plan import StagedPlanId, _digest, _encode


@dataclass(frozen=True)
class MaterializedProof:
    state: SnapshotId
    retained_state: SnapshotId
    first_serial: int
    last_serial: int
    observation: bytes
    pair_digests: tuple[bytes, ...]
    wire: bytes

    @property
    def digest(self) -> bytes:
        return _digest(b"restore-materialized", b"v1", self.wire)


def materialized_proof(
    operation: RestoreOperationId,
    plan: StagedPlanId | RecoveryIntentId,
    state: SnapshotId,
    retained_state: SnapshotId,
    first_serial: int,
    last_serial: int,
    observation: bytes,
    pairs: tuple[bytes, ...],
    *,
    generation: int = 0,
) -> MaterializedProof:
    require(
        type(generation) is int
        and (
            (generation == 0 and type(plan) is StagedPlanId)
            or (
                0 < generation <= MAX_SERIAL
                and type(plan) is RecoveryIntentId
                and (bool(pairs) or first_serial == last_serial)
            )
        ),
        Code.INVALID_CONTENT,
        "invalid Materialized generation or intent",
    )
    require(
        type(first_serial) is int
        and type(last_serial) is int
        and 0 <= first_serial <= last_serial <= MAX_SERIAL
        and len(pairs) <= last_serial - first_serial + 1,
        Code.INVALID_CONTENT,
        "invalid Materialized pair serial interval",
    )
    require(
        len(pairs) <= DEFAULT_LIMITS.entries,
        Code.RESOURCE_LIMIT,
        "Materialized pair count",
    )
    require(
        all(type(pair) is bytes and len(pair) == 32 for pair in pairs)
        and len(set(pairs)) == len(pairs),
        Code.INVALID_CONTENT,
        "invalid Materialized pair digests",
    )
    raw = _encode(
        [
            4,
            1,
            operation.raw,
            generation,
            plan.raw,
            first_serial,
            last_serial,
            state.raw,
            _digest(b"observation", b"v2", observation),
            list(pairs),
        ]
    )
    return MaterializedProof(
        state, retained_state, first_serial, last_serial, observation, pairs, raw
    )


def retained_snapshot(
    actions: tuple[RestoreAction, ...],
) -> tuple[SnapshotId, dict[StoredObjectId, bytes]]:
    rows: list[content.File | content.Directory] = []
    for action in actions:
        before = action.before
        if before is None:
            continue
        if before.mode == 3:
            rows.append(content.Directory(action.slot, TreeId(before.reference)))
        else:
            rows.append(
                content.File(
                    action.slot, content.Mode(before.mode), ContentId(before.reference)
                )
            )
    tree = content.encode_tree(rows)
    tree_id = codec.object_id(tree)
    snapshot = content.encode_snapshot(TreeId(tree_id.raw))
    snapshot_id = codec.object_id(snapshot)
    return SnapshotId(snapshot_id.raw), {tree_id: tree, snapshot_id: snapshot}
