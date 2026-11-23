"""Exclusively publish one authorized copy-out stage or recognize its post-pair."""

import errno
import os
from collections.abc import Iterator
from contextlib import contextmanager

from . import _attachment_linux as native
from . import _observation_linux as linux
from . import observation as obs
from .attachment_writer import _native_errors
from .copy_out_stage_control import CopyOutStageBinding
from .copy_out_stage_native import PrivateCopyOutStage
from .object_files import StoreError

_RENAME_NOREPLACE = 1


class CopyOutPublisher(PrivateCopyOutStage):
    @contextmanager
    def _destination(self, protected: frozenset[obs.NativeIdentity]) -> Iterator[int]:
        with obs._binding(self.plan.parent.components, protected) as chain:
            parent = chain[-1]
            if (
                tuple(self._key(fd) for fd in chain[1:]) != self.plan.parent.keys
                or linux.casefold(parent)
                or len(self.plan.leaf) > obs._name_max(parent, ())
            ):
                raise StoreError(
                    "RecoveryRequired", "copy-out destination parent changed"
                )
            yield parent

    @contextmanager
    def _bound(
        self, seal: CopyOutStageBinding
    ) -> Iterator[tuple[int, int, int, int, int]]:
        with (
            self._staging(seal) as (staging, source),
            self._destination(self._protected()) as parent,
            self._image(parent, self.plan.leaf, seal) as (root, metadata, marker),
        ):
            if native._present(source, self.leaf):
                raise StoreError("RecoveryRequired", "copy-out stage slot reappeared")
            yield staging, parent, root, metadata, marker

    def _protected(self) -> frozenset[obs.NativeIdentity]:
        return frozenset(
            (info.st_dev, info.st_ino)
            for fd in (self.files.root, self.files.objects, self.files.locks)
            for info in (os.fstat(fd),)
        )

    def verify_installed(self, seal: CopyOutStageBinding, *, sync: bool) -> bytes:
        """Verify only the owned post-pair; never install or reconstruct a tree."""
        with (
            _native_errors(),
            self._staging(seal) as (_, source),
            self._destination(self._protected()) as destination,
        ):
            with self._bound(seal):
                pass
            if sync:
                os.fsync(source)
                self.files.event("copy-out-installed-stage-parent-synced")
                os.fsync(destination)
                self.files.event("copy-out-installed-destination-parent-synced")
            evidence = self.verify(seal, sync=sync)
            with self._bound(seal):
                pass
            self.files.event("copy-out-installed-verified")
            return evidence

    def verify_placement(self, seal: CopyOutStageBinding) -> None:
        """Check the pending result's namespace without observing later user contents."""
        with _native_errors():
            for _ in range(2):
                with (
                    self._staging(seal) as (_, source),
                    self._destination(self._protected()) as destination,
                    self._locator(destination, self.plan.leaf, seal),
                ):
                    if native._present(source, self.leaf):
                        raise StoreError(
                            "RecoveryRequired", "copy-out stage slot reappeared"
                        )
            self.files.event("copy-out-result-placement-verified")

    def publish(self, seal: CopyOutStageBinding, evidence: bytes) -> bytes:
        """Recheck the exact pre-pair or owned post-pair; never rebuild or replace."""
        protected = self._protected()
        with (
            _native_errors(),
            self._staging(seal) as (_, source),
            self._destination(protected) as destination,
        ):
            if native._present(source, self.leaf):
                if native._present(destination, self.plan.leaf):
                    raise StoreError(
                        "DestinationExists", "copy-out destination is occupied"
                    )
                private = PrivateCopyOutStage(
                    self.files, self.plan, self.claim, limits=self.limits
                )
                if private.verify(seal, sync=True) != evidence:
                    raise StoreError(
                        "RecoveryRequired", "sealed copy-out inventory changed"
                    )
                # Reopen both paths after the full scan and before acquiring the name.
                self.files.event("copy-out-publication-before-rename")
                with (
                    self._staging(seal) as (_, current_source),
                    self._destination(protected) as current_destination,
                    self._image(current_source, self.leaf, seal),
                ):
                    try:
                        linux._checked(
                            linux._LIBC.renameat2(
                                current_source,
                                self.leaf,
                                current_destination,
                                self.plan.leaf,
                                _RENAME_NOREPLACE,
                            )
                        )
                    except OSError as error:
                        if error.errno in (errno.EEXIST, errno.ENOTEMPTY):
                            raise StoreError(
                                "DestinationExists",
                                "copy-out destination won by another writer",
                            ) from error
                        raise
                    self.files.event("copy-out-publication-renamed")
            elif not native._present(destination, self.plan.leaf):
                raise StoreError(
                    "RecoveryRequired", "copy-out stage and destination are both absent"
                )

            # These are the original bound handles, even if an external writer relocated them.
            os.fsync(source)
            self.files.event("copy-out-publication-stage-parent-synced")
            os.fsync(destination)
            self.files.event("copy-out-publication-destination-parent-synced")
            result = self.verify(seal, sync=True)
            with self._bound(seal):
                pass
            self.files.event("copy-out-publication-verified")
            return result
