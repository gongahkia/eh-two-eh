"""Reconcile an attached Space through its ordinary Save authority."""

import os
import sqlite3
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from . import managed_capture_schema as schema
from .attached_observation import observe_attached
from .attachment_reader import AttachmentEvidence, RecordedPhase, _AttachmentMetadata
from .attachment_writer import _WritableMetadata
from .copy_out_recovery_store import (
    CopyOutRecoveryReader,
    CopyOutRecoveryStore,
    _RecoveryReaderMetadata,
    _RecoveryWriterMetadata,
)
from .detached_store import SaveRequest, SpaceState
from .errors import Code, ContentError
from .identities import CaptureId, RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError, io_error
from .observation import (
    ObservationEvidence,
    ObservationRefused,
    ObservedDirectory,
    _CapturedContents,
)
from .private_store import Capture, CaptureResult, _key, _workspace_id


@dataclass(frozen=True)
class ManagedStatus:
    space: WorkspaceId
    paused: bool
    last_capture: Capture | None
    checked_ns: int | None
    failure: tuple[str, str] | None
    pending_key: bytes | None


def status_fields(status: ManagedStatus) -> dict[str, object]:
    last = status.last_capture
    return {
        "space": status.space.hex(),
        "status": "Paused"
        if status.paused
        else (
            "Blocked"
            if status.failure
            else "Waiting"
            if status.checked_ns is None
            else "Checked"
        ),
        "last_save": None if last is None else last.identity.sequence,
        "last_state": None if last is None else last.snapshot.hex(),
        "checked_ns": status.checked_ns,
        "failure": status.failure,
        "pending_key": None if status.pending_key is None else status.pending_key.hex(),
    }


@dataclass(frozen=True)
class _CheckedContents:
    attachment: AttachmentEvidence
    capture: CaptureId
    state: SnapshotId
    contents: _CapturedContents


class _ManagedReaderMetadata(_RecoveryReaderMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)


class _ManagedWriterMetadata(_RecoveryWriterMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)


def _managed(
    metadata: _AttachmentMetadata,
    db: sqlite3.Connection,
    space: WorkspaceId,
) -> ManagedStatus | None:
    row = db.execute(
        "SELECT paused,last_seq,checked_ns,failure,detail,attempt FROM managed_capture WHERE space=?",
        (space.raw,),
    ).fetchone()
    if row is None:
        return None
    paused, sequence, checked, failure, detail, attempt = row
    return ManagedStatus(
        space,
        bool(paused),
        None if sequence is None else metadata._capture(db, CaptureId(space, sequence)),
        checked,
        None if failure is None else (failure, detail),
        attempt,
    )


def _registered(metadata: _AttachmentMetadata) -> tuple[WorkspaceId, ...]:
    with metadata._reader(), metadata._connection() as db:
        return tuple(
            WorkspaceId(row[0])
            for row in db.execute("SELECT space FROM managed_capture ORDER BY space")
        )


@contextmanager
def _capture_inputs(metadata: _WritableMetadata) -> Iterator[sqlite3.Connection]:
    # Input inspection needs the verified image. Open a writer only if a
    # journal appeared after admission and needs the admitted recovery path.
    with ExitStack() as opened:
        try:
            db = opened.enter_context(metadata._connection())
        except StoreError as error:
            if error.code != "RecoveryRequired":
                raise
            db = opened.enter_context(metadata._connection(read_only=False))
        yield db


class ManagedCaptureReader(CopyOutRecoveryReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _ManagedReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )

    def managed_spaces(self) -> tuple[WorkspaceId, ...]:
        return _registered(self._metadata)

    def inspect_capture_attachment(
        self, space: WorkspaceId
    ) -> AttachmentEvidence | None:
        return self.inspect_claim(space)

    def inspect_managed(self, space: WorkspaceId) -> ManagedStatus | None:
        _workspace_id(space)
        metadata = self._metadata
        with metadata._reader(), metadata._connection() as db:
            return _managed(metadata, db, space)


class ManagedCaptureStore(CopyOutRecoveryStore):
    def __init__(self, metadata: _RecoveryWriterMetadata):
        super().__init__(metadata)
        self._checked_contents: OrderedDict[WorkspaceId, _CheckedContents] = (
            OrderedDict()
        )

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(_ManagedWriterMetadata.initialize(path, repository, timeout=timeout))

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_ManagedWriterMetadata.open(path, repository, timeout=timeout))

    def managed_spaces(self) -> tuple[WorkspaceId, ...]:
        return _registered(self._metadata)

    def _capture_attachment(
        self, db: sqlite3.Connection, space: WorkspaceId
    ) -> AttachmentEvidence | None:
        return self._metadata._claim_evidence(db, space)

    def _refresh_managed_attachment(
        self, attachment: AttachmentEvidence | None
    ) -> AttachmentEvidence | None:
        return attachment

    @contextmanager
    def _observe_capture(
        self,
        attachment: AttachmentEvidence | None,
        known: _CapturedContents | None = None,
    ) -> Iterator[ObservedDirectory]:
        if (
            attachment is None
            or attachment.phase is not RecordedPhase.ACTIVATION
            or attachment.seal is None
        ):
            raise StoreError("RecoveryRequired", "Save needs an active attachment")
        with observe_attached(
            attachment.claim,
            attachment.seal,
            protected=self._metadata._protected_directories(),
            use_ignore_rules=True,
            limits=self._metadata._capture_export_limits,
            # Every Save path verifies the complete retained State before its receipt.
            _verify_detached=False,
            _known_contents=known,
        ) as observed:
            if isinstance(observed, ObservationRefused):
                raise ObservationBlocked(observed)
            yield observed

    def save_attached(self, space: WorkspaceId, key: bytes) -> CaptureResult:
        """Observe and commit an explicit Save under the current capture binding."""
        _key(key)
        metadata = self._metadata
        with metadata._writer(space):
            with metadata._connection(read_only=False) as db:
                expected = metadata._state(db, space)
                prior = metadata._request(db, space, key)
                if prior is not None and prior.result is not None:
                    expected = SpaceState(
                        space, prior.expected_version, prior.parent, None
                    )
                    attachment = None
                else:
                    metadata._require_unowned(db, space)
                    if prior is not None and not prior.eligible:
                        raise StoreError("Stale", "original Save preimage changed")
                    attachment = self._capture_attachment(db, space)
            if prior is not None and (
                prior.result is not None
                or metadata._availability(prior).closure == "verified"
            ):
                return metadata._append_capture_locked(
                    space, prior.snapshot, lambda _: None, expected=expected, key=key
                )
            try:
                with self._observe_capture(attachment) as observed:
                    return metadata._append_capture_locked(
                        space,
                        observed.snapshot,
                        observed.resolve,
                        expected=expected,
                        key=key,
                        reuse_existing=True,
                        observed_objects=observed.objects,
                        canonical_manifests=set(observed._encoded_manifests),
                    )
            except ObservationBlocked as error:
                refusal = error.refusal
                raise StoreError("RecoveryRequired", refusal.describe()) from error

    def register_managed(self, space: WorkspaceId) -> ManagedStatus:
        metadata = self._metadata
        with (
            metadata._writer(space),
            metadata._transaction("managed-registration") as db,
        ):
            attachment = metadata._claim_evidence(db, space)
            if attachment is None or attachment.phase is not RecordedPhase.ACTIVATION:
                raise StoreError(
                    "RecoveryRequired", "managed capture needs an active attachment"
                )
            db.execute(
                "INSERT OR IGNORE INTO managed_capture(space) VALUES(?)", (space.raw,)
            )
            status = _managed(metadata, db, space)
            assert status is not None
            return status

    def pause_managed(self, space: WorkspaceId, paused: bool) -> ManagedStatus:
        if type(paused) is not bool:
            raise TypeError("managed pause preference requires bool")
        metadata = self._metadata
        with metadata._writer(space), metadata._transaction("managed-preference") as db:
            if (
                db.execute(
                    "UPDATE managed_capture SET paused=? WHERE space=?",
                    (int(paused), space.raw),
                ).rowcount
                != 1
            ):
                raise ContentError(
                    Code.UNAVAILABLE, "Space is not registered for managed capture"
                )
            status = _managed(metadata, db, space)
            assert status is not None
            return status

    def _record_observation(
        self,
        space: WorkspaceId,
        *,
        capture: CaptureId | None = None,
        failure: tuple[str, str] | None = None,
    ) -> ManagedStatus:
        metadata = self._metadata
        with metadata._transaction("managed-observation") as db:
            if capture is None:
                assert failure is not None
                code, detail = failure
                db.execute(
                    "UPDATE managed_capture SET checked_ns=?,failure=?,detail=? WHERE space=?",
                    (
                        time.time_ns(),
                        code,
                        detail.encode(errors="backslashreplace").decode()[:2048],
                        space.raw,
                    ),
                )
            else:
                db.execute(
                    """UPDATE managed_capture SET last_seq=?,checked_ns=?,failure=NULL,
                           detail=NULL,attempt=NULL WHERE space=?""",
                    (capture.sequence, time.time_ns(), space.raw),
                )
            status = _managed(metadata, db, space)
            assert status is not None
            return status

    def _resume_managed(
        self,
        expected: SpaceState,
        key: bytes | None,
        pending: SaveRequest | None,
    ) -> CaptureId | None:
        metadata = self._metadata
        if key is None or pending is None:
            return None
        if pending.result is not None:
            replay = SpaceState(
                expected.workspace, pending.expected_version, pending.parent, None
            )
            return metadata._append_capture_locked(
                expected.workspace,
                pending.snapshot,
                lambda _: None,
                expected=replay,
                key=key,
                reuse_existing=True,
            ).capture
        if (pending.expected_version, pending.parent) != (
            expected.version,
            expected.cursor,
        ):
            return None
        try:
            metadata._verify(pending.snapshot)
        except ContentError as error:
            if error.code is not Code.UNAVAILABLE:
                raise
            return None
        return metadata._append_capture_locked(
            expected.workspace,
            pending.snapshot,
            lambda _: None,
            expected=expected,
            key=key,
            reuse_existing=True,
        ).capture

    def _new_capture(
        self,
        expected: SpaceState,
        current: SnapshotId | None,
        key: bytes | None,
        pending: SaveRequest | None,
        attachment: AttachmentEvidence | None,
        on_observed: Callable[[ObservationEvidence], None] | None,
    ) -> CaptureId:
        metadata = self._metadata
        space = expected.workspace
        cached = self._checked_contents.pop(space, None)
        reusable = (
            cached.contents
            if cached is not None
            and cached.attachment == attachment
            and cached.capture == expected.cursor
            and cached.state == current
            else {}
        )
        # These exact manifests were verified before the previous observation
        # was recorded. Publication still rechecks every chunk and full digest.
        retained_manifests = {
            captured.identity for captured in reusable.values() if captured.size > 65536
        }

        def remember(capture: CaptureId, observed: ObservedDirectory) -> CaptureId:
            assert attachment is not None and observed._contents is not None
            self._checked_contents[space] = _CheckedContents(
                attachment, capture, observed.snapshot, observed._contents
            )
            if len(self._checked_contents) > 2:
                self._checked_contents.popitem(last=False)
            return capture

        def append(observed: ObservedDirectory, request_key: bytes) -> CaptureId:
            result = metadata._append_capture_locked(
                space,
                observed.snapshot,
                observed.resolve,
                expected=expected,
                key=request_key,
                reuse_existing=True,
                observed_objects=observed.objects,
                canonical_manifests=retained_manifests | observed._encoded_manifests,
            )
            return remember(result.capture, observed)

        with self._observe_capture(attachment, reusable) as observed:
            if on_observed is not None:
                on_observed(observed.evidence)
            if pending is not None and (pending.expected_version, pending.parent) == (
                expected.version,
                expected.cursor,
            ):
                if pending.snapshot != observed.snapshot:
                    raise StoreError(
                        "RecoveryRequired",
                        "incomplete managed Save differs from current work",
                    )
            else:
                if expected.cursor is not None and current == observed.snapshot:
                    metadata._verify(
                        current, retained_manifests | observed._encoded_manifests
                    )
                    return remember(expected.cursor, observed)
                key = os.urandom(32)
                with metadata._transaction("managed-attempt") as db:
                    db.execute(
                        "UPDATE managed_capture SET attempt=? WHERE space=?",
                        (key, space.raw),
                    )
            assert key is not None
            try:
                return append(observed, key)
            except ContentError as error:
                if error.code != Code.UNAVAILABLE or not observed._reused_contents:
                    raise
            frozen = observed.snapshot

        # Rebuild missing retained frames only from the original pending State.
        with self._observe_capture(attachment, {}) as observed:
            if on_observed is not None:
                on_observed(observed.evidence)
            if observed.snapshot != frozen:
                raise StoreError(
                    "RecoveryRequired",
                    "incomplete managed Save differs from current work",
                )
            return append(observed, key)

    def reconcile_managed(
        self,
        space: WorkspaceId,
        *,
        on_observed: Callable[[ObservationEvidence], None] | None = None,
    ) -> ManagedStatus:
        """Record one complete observation or retain the prior checked capture."""
        metadata = self._metadata
        with metadata._writer(space):
            status = None
            try:
                with _capture_inputs(metadata) as db:
                    status = _managed(metadata, db, space)
                    if status is None:
                        raise ContentError(
                            Code.UNAVAILABLE,
                            "Space is not registered for managed capture",
                        )
                    if status.paused:
                        return status
                    expected = metadata._state(db, space)
                    current = (
                        None
                        if expected.cursor is None
                        else metadata._capture(db, expected.cursor).snapshot
                    )
                    key = status.pending_key
                    pending = None if key is None else metadata._request(db, space, key)
                    metadata._require_unowned(db, space)
                    attachment = self._capture_attachment(db, space)
                attachment = self._refresh_managed_attachment(attachment)
                resumed = self._resume_managed(expected, key, pending)
                if resumed is not None:
                    self._record_observation(space, capture=resumed)
                    with metadata._connection() as db:
                        expected = metadata._state(db, space)
                        current = (
                            None
                            if expected.cursor is None
                            else metadata._capture(db, expected.cursor).snapshot
                        )
                    key, pending = None, None
                capture = self._new_capture(
                    expected, current, key, pending, attachment, on_observed
                )
            except ObservationBlocked as error:
                return self._record_observation(
                    space, failure=(str(error.refusal.code), error.refusal.describe())
                )
            except OSError as error:
                if status is None:
                    raise
                problem = io_error(error)
                return self._record_observation(
                    space, failure=(problem.code, str(problem))
                )
            except (ContentError, StoreError) as error:
                if status is None or (
                    isinstance(error, StoreError) and error.code == "UncertainCommit"
                ):
                    raise
                return self._record_observation(
                    space, failure=(str(error.code), str(error))
                )
            return self._record_observation(space, capture=capture)


class ObservationBlocked(Exception):
    def __init__(self, refusal: ObservationRefused):
        self.refusal = refusal
