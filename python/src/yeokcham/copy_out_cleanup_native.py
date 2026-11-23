"""Remove an owned locator from the output by retaining it in the private store."""

import os
from collections.abc import Iterator
from contextlib import contextmanager

from . import _attachment_linux as native
from . import _observation_linux as linux
from .attachment_writer import _native_errors
from .copy_out_publish_native import _RENAME_NOREPLACE, CopyOutPublisher
from .copy_out_stage_control import CopyOutStageBinding
from .object_files import StoreError


class CopyOutCleaner(CopyOutPublisher):
    @property
    def retained_leaf(self) -> bytes:
        return b"locator-" + self.leaf

    @contextmanager
    def _placement(self, seal: CopyOutStageBinding) -> Iterator[tuple[int, int]]:
        with (
            self._staging(seal) as (_, stage),
            self._destination(self._protected()) as parent,
            self._owned_root(parent, self.plan.leaf, seal) as root,
        ):
            if native._present(stage, self.leaf):
                raise StoreError("RecoveryRequired", "copy-out stage slot reappeared")
            yield stage, root

    def _retained(self, stage: int, root: int, seal: CopyOutStageBinding) -> None:
        if native._present(root, native._META):
            raise StoreError(
                "RecoveryRequired", "copy-out locator path is still occupied"
            )
        with self._claim_at(stage, self.retained_leaf, seal) as (metadata, _):
            self._only_claim(metadata)

    def clean(self, seal: CopyOutStageBinding) -> None:
        """Verify the exact pre/post pair and sync both sides of one exclusive move."""
        with _native_errors():
            with self._placement(seal) as (stage, root):
                retained = native._present(stage, self.retained_leaf)
                if not retained:
                    with self._claim_at(root, native._META, seal) as (metadata, _):
                        self._only_claim(metadata)
            if not retained:
                self.files.event("copy-out-cleanup-before-move")
                with self._placement(seal) as (stage, root):
                    # Close the sampler before rename, which changes its ctime.
                    with self._claim_at(root, native._META, seal) as (metadata, _):
                        self._only_claim(metadata)
                    linux._checked(
                        linux._LIBC.renameat2(
                            root,
                            native._META,
                            stage,
                            self.retained_leaf,
                            _RENAME_NOREPLACE,
                        )
                    )
                    self.files.event("copy-out-cleanup-moved")
                    self._retained(stage, root, seal)

            with self._placement(seal) as (stage, root):
                self._retained(stage, root, seal)
                os.fsync(stage)
                self.files.event("copy-out-cleanup-retention-synced")
                os.fsync(root)
                self.files.event("copy-out-cleanup-output-synced")
            with self._placement(seal) as (stage, root):
                self._retained(stage, root, seal)
            self.files.event("copy-out-cleanup-verified")
