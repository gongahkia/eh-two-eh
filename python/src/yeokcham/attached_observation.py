"""Bounded read-only observation of an already admitted attachment."""

import os
from collections.abc import Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager

from . import _attachment_linux as native
from . import _observation_linux as linux
from . import observation as obs
from .attachment_control import AttachmentClaim, AttachmentSeal, NativeKey
from .object_files import StoreError


def _attachment_binding(
    claim: AttachmentClaim,
    seal: AttachmentSeal,
    root: bytes,
    protected: frozenset[obs.NativeIdentity],
) -> obs._Bind:
    first_marker: tuple[obs.NativeStamp, obs.NativeStamp] | None = None

    @contextmanager
    def bind() -> Iterator[tuple[int, ...]]:
        nonlocal first_marker
        with ExitStack() as descriptors:
            with obs._operation((), binding=True):
                obs._components(root)
                try:
                    boot = native.boot_id()
                    if boot != seal.root.boot:
                        raise obs._Refusal("Scope", (), "attachment boot changed")
                    parents = descriptors.enter_context(
                        native._anchor_chain(claim.parent, boot, protected)
                    )
                    staging = descriptors.enter_context(
                        native._anchor(claim.staging, boot, protected)
                    )
                    fd = descriptors.enter_context(
                        obs._fd(linux.open_at(parents[-1], claim.leaf, linux.DIRECTORY))
                    )
                    marker, metadata = descriptors.enter_context(
                        native._marker_evidence(
                            fd, boot, seal, adopted=claim.adopted is not None
                        )
                    )
                    if native._present(staging, claim.token.hex().encode("ascii")):
                        raise obs._Refusal(
                            "Scope", (), "attachment staging slot is occupied"
                        )
                    stamps = (
                        obs._stamp(os.fstat(marker)),
                        obs._stamp(os.fstat(metadata)),
                    )
                    if first_marker is None:
                        first_marker = stamps
                    elif stamps != first_marker:
                        raise obs._Refusal("Unstable", (), "attachment marker changed")
                except (native._Mismatch, StoreError, ValueError) as error:
                    raise obs._Refusal(
                        "Scope", (), "cannot verify attached root and marker"
                    ) from error
            yield (*parents, fd)

    return bind


def observe_attached(
    claim: AttachmentClaim,
    seal: AttachmentSeal,
    *,
    limits: obs.ObservationLimits = obs.DEFAULT_LIMITS,
    protected: frozenset[obs.NativeIdentity] = frozenset(),
    include_native_keys: bool = False,
    use_ignore_rules: bool = False,
    fixed_rules: obs.FixedRules | None = None,
    alternate_rules: obs.FixedRules | None = None,
    discover_rules: bool = False,
    _verify_detached: bool = True,
    _retain_frames: bool = True,
    _known_contents: obs._CapturedContents | None = None,
) -> AbstractContextManager[obs.ObservedDirectory | obs.ObservationRefused]:
    """Observe an exact admitted binding while excluding its authenticated marker.

    Save writers can verify the closure from the retained Store instead of the
    detached spool. Both native passes and the binding recheck still run.
    """
    root = b"/home/" + b"/".join((*claim.parent.components, claim.leaf))

    def key(fd: int) -> NativeKey:
        try:
            found = native._key(fd, seal.root.boot, allow_symlink=True)
        except native._Mismatch as error:
            raise obs._Refusal(
                "UnsupportedNative", (), "attachment file handle"
            ) from error
        if found.scope != seal.root.scope:
            raise obs._Refusal("UnsupportedNative", (), "attachment scope changed")
        return found

    return obs._observe_bound(
        root,
        _attachment_binding(claim, seal, root, protected),
        limits,
        protected,
        root_metadata=native._META,
        native_key=key if include_native_keys else None,
        use_ignore_rules=use_ignore_rules or fixed_rules is not None,
        fixed_rules=fixed_rules,
        alternate_rules=alternate_rules,
        discover_rules=discover_rules,
        _verify_detached=_verify_detached,
        _retain_frames=_retain_frames,
        _known_contents=_known_contents,
    )
