"""Freshly verify and sync both retained Safety stages."""

from . import codec
from .attachment_reader import _AttachmentMetadata
from .identities import SnapshotId
from .restore_applying_store import _Application
from .restore_materialized_native import MaterializationProblem, _survey_errors
from .restore_recovery_native import verify_recovery_retention
from .restore_safety_materialized_native import (
    NativeSafetyMaterialization,
    SafetyInventories,
)
from .restore_safety_materialized_store import _Coverage
from .restore_safety_native import safety_binding
from .restore_staged_plan import _digest, _encode, _timestamp


def numbered_digest(evidence: bytes) -> bytes:
    return _digest(b"restore-safety-done-stage", b"v1", evidence)


def verify_stages(
    metadata: _AttachmentMetadata,
    context: _Application,
    coverage: _Coverage,
    retained: SnapshotId,
    live: bytes,
    historical: bytes,
    inventories: SafetyInventories,
) -> tuple[bytes, bytes]:
    plan = coverage.ready.plan
    expected = plan.draft.stage_state
    allow_rebind = plan.intent.generation == 1
    earlier = verify_recovery_retention(
        metadata, context, expected, historical, allow_rebind=allow_rebind
    )
    with _survey_errors("retention"):
        native = NativeSafetyMaterialization(
            metadata,
            context.inputs,
            plan,
            live,
            inventories,
            retained_only=True,
            physical=safety_binding(
                metadata, context, plan.intent.generation, plan.stage
            ),
        )
    numbered = native._retained(
        tuple(map(native._physical_action, coverage.actions)), sync=True
    )
    metadata._event("restore-safety-retention-synced")
    if (
        verify_recovery_retention(
            metadata,
            context,
            expected,
            historical,
            sync=False,
            allow_rebind=allow_rebind,
        )
        != earlier
    ):
        raise MaterializationProblem(
            "retention", "earlier originals changed while verifying both Safety stages"
        )
    native._recheck_retained(numbered)

    root = numbered.root
    slots: list[codec.Value] = []
    for leaf, sample in sorted(numbered.slots.items()):
        members: list[codec.Value] = []
        for path, entry in sorted(sample.entries.items()):
            assert entry.key is not None
            stamp = entry.stamp
            members.append(
                [
                    list(path),
                    entry.key.in_scope(plan.stage.scope).value(),
                    stamp.mode,
                    stamp.size,
                    _timestamp(stamp.modified_ns),
                    _timestamp(stamp.changed_ns),
                ]
            )
        image = sample.image.value()
        image[0] = sample.image.key.in_scope(plan.stage.scope).value()
        slots.append([leaf, image, members])
    evidence = _encode(
        [
            1,
            plan.intent.operation.raw,
            plan.intent.generation,
            plan.stage.value(),
            retained.raw,
            [
                root.mode,
                root.links,
                _timestamp(root.modified_ns),
                _timestamp(root.changed_ns),
            ],
            slots,
        ]
    )
    return evidence, earlier
