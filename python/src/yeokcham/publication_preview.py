"""Bind a scoped publication preview to an exact retained local Save."""

from dataclasses import dataclass

from .copy_out_recovery_store import CopyOutRecoveryReader
from .identities import CaptureId, RepositoryId, SnapshotId
from .private_store import Capture
from .public_projection import PublicProjection, Resolver, Selection, project_public


@dataclass(frozen=True)
class SavedPublicationPreview:
    repository: RepositoryId
    source: Capture
    selections: tuple[Selection, ...]
    projection: PublicProjection


def preview_saved_publication(
    reader: CopyOutRecoveryReader,
    source: CaptureId,
    *,
    basis: SnapshotId,
    public: Resolver,
    selections: tuple[Selection, ...],
) -> SavedPublicationPreview:
    """Project from acknowledged history while protecting the source object reads."""
    metadata = reader._metadata
    with metadata._reader():
        with metadata._connection() as db:
            capture = metadata._capture(db, source)
        projection = project_public(
            basis=basis,
            public=public,
            source=capture.snapshot,
            private=metadata._files.read,
            selections=selections,
        )
    return SavedPublicationPreview(
        metadata.repository,
        capture,
        tuple(sorted(selections, key=lambda item: item.path)),
        projection,
    )
