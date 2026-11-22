"""Read the live tree and exact earlier stage while the paused owner is held."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from . import _attachment_linux as native
from . import _observation_linux as linux
from . import observation as obs
from .attached_observation import observe_attached
from .attachment_reader import _AttachmentMetadata
from .attachment_writer import _native_errors
from .errors import Code, ContentError
from .identities import SnapshotId
from .object_files import StoreError
from .restore_apply_native import _original_keys
from .restore_applying_store import _Application
from .restore_prepared_store import _private_stage
from .restore_stage import load_state, surveyed
from .restore_staged_plan import (
    _digest,
    _encode,
    _keys,
    _observation,
    _observation_entries,
    _timestamp,
)


@dataclass(frozen=True)
class RecoverySurvey:
    live: obs.ObservedDirectory
    stage: obs.ObservedDirectory
    observation: bytes
    stage_evidence: bytes

    @property
    def observed(self) -> SnapshotId:
        return self.live.snapshot

    @property
    def observation_digest(self) -> bytes:
        return _digest(b"observation", b"v2", self.observation)


def stage_digest(raw: bytes) -> bytes:
    return _digest(b"restore-recovery-stage", b"v1", raw)


@contextmanager
def survey_recovery(
    metadata: _AttachmentMetadata, context: _Application
) -> Iterator[RecoverySurvey]:
    staged = context.prepared.staged
    private = _private_stage(metadata, context.inputs)
    attachment = context.inputs.attachment
    assert attachment.seal is not None

    @contextmanager
    def bind_stage() -> Iterator[tuple[int, ...]]:
        if private.locate(staged.nonce) != b"0":
            raise StoreError("RecoveryRequired", "unverified earlier restore stage")
        with (
            obs._fd(os.open(b"/", linux.DIRECTORY)) as system,
            private._owner() as owner,
            private._generation(owner, b"0", staged.stage) as generation,
        ):
            if native._present(generation, b".git"):
                raise StoreError(
                    "RecoveryRequired", "unverified entry in earlier restore stage"
                )
            yield system, owner, generation

    with (
        _native_errors(),
        obs._observe_bound(
            b"earlier restore stage",
            bind_stage,
            obs.DEFAULT_LIMITS,
            frozenset(),
            native_key=private._key,
        ) as staged_result,
        observe_attached(
            attachment.claim,
            attachment.seal,
            include_native_keys=True,
            protected=metadata._protected_directories(),
        ) as live_result,
    ):
        stage = surveyed(staged_result)
        live = surveyed(live_result)
        stage_state = load_state(stage.snapshot, stage.resolve)
        live_state = load_state(live.snapshot, live.resolve)
        stage_keys = _keys(stage.evidence, staged.stage)
        live_keys = _keys(live.evidence, attachment.seal.root)
        displaced = {
            action.path
            for ordinal in range(context.total)
            if (action := context.action(ordinal)).before is not None
        }
        accounted_for = {*live_keys.values(), *stage_keys.values()}
        for path, key in _original_keys(staged).items():
            if key not in accounted_for and any(
                path[:length] in displaced for length in range(1, len(path) + 1)
            ):
                raise StoreError(
                    "RecoveryRequired", f"unlocated displaced original at {path!r}"
                )
        stamp = stage.evidence.root
        stage_evidence = _encode(
            [
                1,
                context.operation.identity.raw,
                0,
                staged.stage.value(),
                stage.snapshot.raw,
                [
                    stamp.mode,
                    stamp.links,
                    _timestamp(stamp.modified_ns),
                    _timestamp(stamp.changed_ns),
                ],
                _observation_entries(stage_state, stage.evidence, stage_keys),
            ]
        )
        with obs._observe_bound(
            b"earlier restore stage",
            bind_stage,
            obs.DEFAULT_LIMITS,
            frozenset(),
            native_key=private._key,
        ) as rechecked:
            current = surveyed(rechecked)
            if (
                current.snapshot,
                current.evidence.root,
                current.evidence.ancestry,
                current.evidence.entries,
            ) != (
                stage.snapshot,
                stamp,
                stage.evidence.ancestry,
                stage.evidence.entries,
            ):
                raise ContentError(
                    Code.INTEGRITY, "earlier restore stage changed during survey"
                )
        yield RecoverySurvey(
            live,
            stage,
            _encode(_observation(context.inputs, live_state, live, live_keys)),
            stage_evidence,
        )
