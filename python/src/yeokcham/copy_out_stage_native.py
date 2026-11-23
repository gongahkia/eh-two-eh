"""Build and resample one sealed copy-out tree inside the private store."""

import hashlib
import os
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager

from . import _attachment_linux as native
from . import _observation_linux as linux
from . import codec
from . import observation as obs
from .attachment_control import NativeKey
from .attachment_writer import _native_errors
from .copy_out_plan import CopyOutPlan
from .copy_out_stage_control import MAX_CLAIM_BYTES, CopyOutClaim, CopyOutStageBinding
from .errors import Code, ContentError
from .object_files import ObjectFiles, StoreError, private_stat
from .restore_stage import (
    StageState,
    StageSurvey,
    _check_stage_permissions,
    _sync_stage_tree,
    _write_entry,
    surveyed,
)
from .restore_staged_plan import _keys, _timestamp

_MARKER = b"claim.cbor"


class PrivateCopyOutStage:
    def __init__(
        self,
        files: ObjectFiles,
        plan: CopyOutPlan,
        claim: CopyOutClaim,
        *,
        limits: obs.ObservationLimits = obs.DEFAULT_LIMITS,
    ):
        self.files = files
        self.plan = plan
        self.claim = claim
        self.limits = limits
        self.leaf = claim.token.hex().encode("ascii")
        self.marker_bytes = claim.encode()

    def _key(self, fd: int) -> NativeKey:
        key = native._key(fd, self.plan.store_root.boot, allow_symlink=True)
        if key.scope != self.plan.store_root.scope:
            raise StoreError(
                "RecoveryRequired", "copy-out private stage crossed a mount"
            )
        return key

    @contextmanager
    def _parents(self, *, create: bool = False) -> Iterator[tuple[int, int]]:
        with _native_errors(), ExitStack() as stack:
            self.files.check_binding()
            root = self.files.root
            if (
                native.boot_id() != self.plan.store_root.boot
                or self._key(root) != self.plan.store_root
            ):
                raise StoreError(
                    "RecoveryRequired", "copy-out private store binding changed"
                )
            directories = []
            for name in (b"staging", b"copy-out"):
                if create:
                    try:
                        os.mkdir(name, 0o700, dir_fd=root)
                    except FileExistsError:
                        pass
                child = stack.enter_context(
                    obs._fd(linux.open_at(root, name, linux.DIRECTORY))
                )
                private_stat(child, directory=True)
                self._key(child)
                if linux.casefold(child):
                    raise StoreError(
                        "RecoveryRequired", "casefold copy-out staging parent"
                    )
                if create:
                    os.fsync(root)
                directories.append(child)
                root = child
            yield directories[0], directories[1]

    def build(self, target: StageState) -> CopyOutStageBinding:
        with self._parents(create=True) as (staging, parent):
            staging_key, parent_key = self._key(staging), self._key(parent)
            # A build attempt's slot is already bound to the original Plan in SQL.
            os.mkdir(self.leaf, 0o700, dir_fd=parent)
            with obs._fd(linux.open_at(parent, self.leaf, linux.DIRECTORY)) as root:
                private_stat(root, directory=True)
                root_key = self._key(root)
                self.files.event("copy-out-stage-created")
                for path in target.children.get((), ()):
                    _write_entry(root, path[-1], target, path)
                    self.files.event("copy-out-stage-entry-written")
                os.mkdir(native._META, 0o700, dir_fd=root)
                with obs._fd(
                    linux.open_at(root, native._META, linux.DIRECTORY)
                ) as metadata:
                    private_stat(metadata, directory=True)
                    flags = (
                        os.O_WRONLY
                        | os.O_CREAT
                        | os.O_EXCL
                        | os.O_NOFOLLOW
                        | os.O_CLOEXEC
                    )
                    with obs._fd(
                        os.open(_MARKER, flags, 0o400, dir_fd=metadata)
                    ) as marker:
                        if os.write(marker, self.marker_bytes) != len(
                            self.marker_bytes
                        ):
                            raise OSError("short copy-out locator write")
                        result = CopyOutStageBinding(
                            staging_key,
                            parent_key,
                            root_key,
                            self._key(metadata),
                            self._key(marker),
                        )
                self.files.event("copy-out-stage-built")
                return result

    @contextmanager
    def _staging(self, seal: CopyOutStageBinding) -> Iterator[tuple[int, int]]:
        with self._parents() as (staging, parent):
            if (self._key(staging), self._key(parent)) != (seal.staging, seal.parent):
                raise StoreError("RecoveryRequired", "copy-out staging parents changed")
            yield staging, parent

    @contextmanager
    def _claim_at(
        self, parent: int, leaf: bytes, seal: CopyOutStageBinding
    ) -> Iterator[tuple[int, int]]:
        with (
            obs._fd(linux.open_at(parent, leaf, linux.DIRECTORY)) as metadata,
            obs._fd(linux.open_at(metadata, _MARKER, linux.REGULAR)) as marker,
        ):
            private_stat(metadata, directory=True)
            info = os.fstat(marker)
            metadata_stamp = obs._stamp(os.fstat(metadata))
            if (
                (self._key(metadata), self._key(marker)) != (seal.metadata, seal.marker)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o400
                or info.st_nlink != 1
                or info.st_size != len(self.marker_bytes)
                or os.read(marker, MAX_CLAIM_BYTES + 1) != self.marker_bytes
                or obs._stamp(info) != obs._stamp(os.fstat(marker))
            ):
                raise StoreError(
                    "RecoveryRequired", "copy-out private stage or locator changed"
                )
            obs._same(obs._stamp(os.fstat(metadata)), metadata_stamp, ())
            yield metadata, marker
            obs._same(obs._stamp(os.fstat(metadata)), metadata_stamp, ())

    @contextmanager
    def _locator(
        self, parent: int, leaf: bytes, seal: CopyOutStageBinding
    ) -> Iterator[tuple[int, int, int]]:
        with (
            self._owned_root(parent, leaf, seal) as root,
            self._claim_at(root, native._META, seal) as (metadata, marker),
        ):
            yield root, metadata, marker

    @contextmanager
    def _owned_root(
        self, parent: int, leaf: bytes, seal: CopyOutStageBinding
    ) -> Iterator[int]:
        with obs._fd(linux.open_at(parent, leaf, linux.DIRECTORY)) as root:
            if self._key(root) != seal.root:
                raise StoreError("RecoveryRequired", "copy-out root changed")
            private_stat(root, directory=True)
            yield root

    @staticmethod
    def _only_claim(metadata: int) -> None:
        stamp = obs._stamp(os.fstat(metadata))
        with os.scandir(metadata) as entries:
            member = next(entries, None)
            if (
                member is None
                or os.fsencode(member.name) != _MARKER
                or next(entries, None)
            ):
                raise StoreError(
                    "RecoveryRequired",
                    "unexpected copy-out locator directory entry",
                )
        obs._same(obs._stamp(os.fstat(metadata)), stamp, ())

    @contextmanager
    def _image(
        self, parent: int, leaf: bytes, seal: CopyOutStageBinding
    ) -> Iterator[tuple[int, int, int]]:
        with self._locator(parent, leaf, seal) as (root, metadata, marker):
            self._only_claim(metadata)
            # Ordinary observation omits root .git. It is foreign in this private tree.
            if native._present(root, b".git"):
                raise StoreError(
                    "RecoveryRequired", "unexpected private copy-out entry .git"
                )
            yield root, metadata, marker

    @contextmanager
    def _bound(
        self, seal: CopyOutStageBinding
    ) -> Iterator[tuple[int, int, int, int, int]]:
        with (
            self._staging(seal) as (staging, parent),
            self._image(parent, self.leaf, seal) as (root, metadata, marker),
        ):
            yield staging, parent, root, metadata, marker

    def _survey(self, seal: CopyOutStageBinding) -> StageSurvey:
        @contextmanager
        def bind() -> Iterator[tuple[int, ...]]:
            with (
                obs._fd(os.open(b"/", linux.DIRECTORY)) as system,
                self._bound(seal) as (staging, parent, root, _, _),
            ):
                yield system, staging, parent, root

        with obs._observe_bound(
            b"private copy-out stage",
            bind,
            self.limits,
            frozenset(),
            root_metadata=native._META,
            native_key=self._key,
            copy_ignore_bytes=True,
        ) as observed:
            result = surveyed(observed)
            if result.snapshot != self.plan.target_state:
                raise ContentError(
                    Code.INTEGRITY, "copy-out stage differs from the exact Save"
                )
            _check_stage_permissions(result.evidence)
            _keys(result.evidence, seal.root)
            return StageSurvey(result.snapshot, result.evidence)

    def verify(self, seal: CopyOutStageBinding, *, sync: bool) -> bytes:
        with _native_errors():
            first = self._survey(seal)
            if sync:
                with self._bound(seal) as (staging, parent, root, metadata, marker):
                    marker_before = obs._stamp(os.fstat(marker))
                    metadata_before = obs._stamp(os.fstat(metadata))
                    os.fsync(marker)
                    os.fsync(metadata)
                    _sync_stage_tree(root, first.evidence, self._key)
                    for fd in (parent, staging, self.files.root):
                        os.fsync(fd)
                    obs._same(obs._stamp(os.fstat(marker)), marker_before, ())
                    obs._same(obs._stamp(os.fstat(metadata)), metadata_before, ())
                self.files.event("copy-out-stage-synced")
            last = self._survey(seal)
            left, right = first.evidence, last.evidence
            if (left.root, left.ancestry, left.entries) != (
                right.root,
                right.ancestry,
                right.entries,
            ):
                raise StoreError(
                    "RecoveryRequired", "copy-out stage changed during verification"
                )

        digest = hashlib.sha256(b"yeokcham/copy-out-stage/v1\0")
        digest.update(codec.encode([self.marker_bytes, seal.encode(), right.root.mode]))
        for entry in sorted(right.entries, key=lambda member: member.path):
            assert entry.key is not None
            digest.update(
                codec.encode(
                    [
                        list(entry.path),
                        entry.key.value(),
                        entry.stamp.mode,
                        _timestamp(entry.stamp.modified_ns),
                        _timestamp(entry.stamp.changed_ns),
                    ]
                )
            )
        return digest.digest()
