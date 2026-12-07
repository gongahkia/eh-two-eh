"""Verify isolated archive completion receipts before authenticated readback."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

from . import archive_range, codec
from .archive_coverage import (
    ArchiveBase,
    ArchiveHistory,
    CiphertextId,
    VerifiedHistoryCoverage,
    _read_manifest,
    _verified_objects,
    archived_object_reader,
    check_save_range,
    read_archive_metadata,
    verify_archived_saves,
    verify_history_coverage,
)
from .archive_crypto import AccountId, ArchiveBlobKind, ArchiveEpochId, ArchiveScope
from .archive_image import archive_image
from .archive_recovery_key import recover_epoch_key
from .errors import Code, require
from .identities import CaptureId, RepositoryId, SnapshotId, StoredObjectId
from .restore_operation_progress import RestoreOperationId
from .retained_roots import RESTORE_STATE_ROLES
from .signing_provider import verify_ed25519
from .snapshot_packet import SnapshotPacket, freeze_snapshot

_DOMAIN = b"yeokcham/reference/archive-completion/v2\0"


@dataclass(frozen=True)
class ArchiveCompletion:
    scope: ArchiveScope
    generation: int
    manifest: CiphertextId

    def signing_bytes(self) -> bytes:
        scope = self.scope
        require(
            type(scope) is ArchiveScope
            and scope.kind is ArchiveBlobKind.MANIFEST
            and type(scope.account) is AccountId
            and type(scope.repository) is RepositoryId
            and type(scope.epoch) is ArchiveEpochId
            and type(self.generation) is int
            and 0 <= self.generation < 2**63
            and type(self.manifest) is CiphertextId,
            Code.INVALID_CONTENT,
            "exact completed archive manifest and generation required",
        )
        return _DOMAIN + codec.encode(
            [
                2,
                scope.account.raw,
                scope.repository.raw,
                scope.epoch.raw,
                self.generation,
                self.manifest.raw,
            ]
        )


def verify_completed_history_coverage(
    *,
    expected_completion: ArchiveCompletion,
    trusted_receipt_key: bytes,
    signature: bytes,
    key: bytes,
    expected: ArchiveHistory,
    encrypted_manifest: bytes,
    read: Callable[[CiphertextId], bytes | None],
    base: ArchiveBase | None = None,
) -> VerifiedHistoryCoverage:
    """Verify a receipt for the locally expected manifest and prove every blob."""
    verify_ed25519(trusted_receipt_key, expected_completion.signing_bytes(), signature)
    return verify_history_coverage(
        scope=expected_completion.scope,
        key=key,
        expected=expected,
        acknowledged_manifest=expected_completion.manifest,
        encrypted_manifest=encrypted_manifest,
        read=read,
        base=base,
    )


def recover_archived_save(
    *,
    capture: CaptureId,
    expected_completion: ArchiveCompletion,
    trusted_receipt_key: bytes,
    signature: bytes,
    recovery_key: bytes,
    wrapped_key: bytes,
    expected: ArchiveHistory,
    encrypted_manifest: bytes,
    read: Callable[[CiphertextId], bytes | None],
    base: ArchiveBase | None = None,
) -> SnapshotPacket:
    """Recover one exact Save using a pinned receipt and a separately held key."""
    scope, key = _unseal_receipt(
        expected_completion, trusted_receipt_key, signature, recovery_key, wrapped_key
    )
    manifest = expected_completion.manifest
    catalog = _read_manifest(scope, key, manifest, encrypted_manifest, read)
    require(
        catalog.history == expected,
        Code.INTEGRITY,
        "archive history differs from exact backup",
    )
    selected = next(
        (saved for saved in expected.saves if saved.capture == capture), None
    )
    require(
        selected is not None,
        Code.UNAVAILABLE,
        "exact Save absent from completed archive",
    )
    assert selected is not None
    if catalog.version in (3, 4, archive_range.CATALOG_VERSION):
        # The receipt pins the catalog and metadata. Verify only the closure
        # of this exact Save, keeping recovery independent of other segments.
        image = read_archive_metadata(scope, key, catalog, read)
        if catalog.version == archive_range.CATALOG_VERSION:
            check_save_range(image, scope.repository, expected)
        else:
            with archive_image(image, scope.repository) as (db, _):
                verify_archived_saves(db, expected)
        return freeze_snapshot(
            selected.state, archived_object_reader(scope, key, catalog, read, base).get
        )
    _, objects, _ = _verified_objects(
        scope=scope,
        key=key,
        expected=expected,
        acknowledged_manifest=manifest,
        encrypted_manifest=encrypted_manifest,
        read=read,
        base=base,
    )
    return freeze_snapshot(selected.state, objects.get)


def recover_archived_restore(
    *,
    operation: RestoreOperationId,
    snapshot: SnapshotId,
    expected_completion: ArchiveCompletion,
    trusted_receipt_key: bytes,
    signature: bytes,
    recovery_key: bytes,
    wrapped_key: bytes,
    expected: ArchiveHistory,
    encrypted_manifest: bytes,
    read: Callable[[CiphertextId], bytes | None],
    base: ArchiveBase | None = None,
) -> SnapshotPacket:
    """Recover an exact restore State for use as an ordinary Save on a fresh device."""
    if type(operation) is not RestoreOperationId or type(snapshot) is not SnapshotId:
        raise TypeError("exact restore operation and State required")
    _, objects, image = recover_archive_objects(
        expected_completion=expected_completion,
        trusted_receipt_key=trusted_receipt_key,
        signature=signature,
        recovery_key=recovery_key,
        wrapped_key=wrapped_key,
        expected=expected,
        encrypted_manifest=encrypted_manifest,
        read=read,
        base=base,
    )
    with archive_image(image, expected_completion.scope.repository) as (db, _):
        roles = db.execute(
            "SELECT role FROM restore_operation_root WHERE operation=? AND root=?",
            (operation.raw, snapshot.raw),
        )
        require(
            any(role in RESTORE_STATE_ROLES for (role,) in roles),
            Code.UNAVAILABLE,
            "exact State absent from the archived restore",
        )
    return freeze_snapshot(snapshot, objects.get)


def recover_archive_objects(
    *,
    expected_completion: ArchiveCompletion,
    trusted_receipt_key: bytes,
    signature: bytes,
    recovery_key: bytes,
    wrapped_key: bytes,
    expected: ArchiveHistory,
    encrypted_manifest: bytes,
    read: Callable[[CiphertextId], bytes | None],
    base: ArchiveBase | None = None,
) -> tuple[VerifiedHistoryCoverage, Mapping[StoredObjectId, bytes], bytes]:
    """Recover authenticated metadata and immutable objects without installing a store."""
    scope, key = _unseal_receipt(
        expected_completion, trusted_receipt_key, signature, recovery_key, wrapped_key
    )
    return _verified_objects(
        scope=scope,
        key=key,
        expected=expected,
        acknowledged_manifest=expected_completion.manifest,
        encrypted_manifest=encrypted_manifest,
        read=read,
        base=base,
    )


def _unseal_receipt(
    expected: ArchiveCompletion,
    public_key: bytes,
    signature: bytes,
    recovery_key: bytes,
    wrapped_key: bytes,
) -> tuple[ArchiveScope, bytes]:
    verify_ed25519(public_key, expected.signing_bytes(), signature)
    scope = expected.scope
    return scope, recover_epoch_key(
        replace(scope, kind=ArchiveBlobKind.RECOVERY_KEY), recovery_key, wrapped_key
    )
