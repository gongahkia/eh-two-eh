"""Explain one managed path with the same rule parser and pruning as capture."""

import os
import stat
from contextlib import ExitStack
from dataclasses import dataclass

from . import _observation_linux as linux
from . import observation as obs
from .attached_observation import _attachment_binding
from .attachment_reader import AttachmentEvidence, RecordedPhase
from .errors import Code, ContentError
from .ignore_rules import IgnoreBudget, IgnoreRule, IgnoreSyntax, parse_rules, winner
from .object_files import StoreError


@dataclass(frozen=True)
class IgnoreExplanation:
    ignored: bool
    matched_path: obs.RawPath | None = None
    source: obs.RawPath | None = None
    line: int | None = None


def ignore_path(raw: bytes) -> obs.RawPath:
    parts = tuple(raw.split(b"/"))
    if (
        not 1 <= len(parts) <= 64
        or len(raw) > 4095
        or any(
            not 1 <= len(part) <= 255 or part in (b".", b"..") or b"\0" in part
            for part in parts
        )
    ):
        raise ValueError("expected a relative byte path within the Space")
    return parts


def _rules(
    fd: int,
    path: obs.RawPath,
    evidence: list[tuple[obs.RawPath, obs.NativeStamp | None]],
) -> tuple[IgnoreRule, ...]:
    name = obs._IGNORE
    file = (*path, name)
    try:
        pin = linux.open_at(fd, name, linux.PIN)
    except FileNotFoundError:
        evidence.append((file, None))
        return ()
    with obs._fd(pin):
        stamp = obs._stamp(os.fstat(pin))
        if not stat.S_ISREG(stamp.mode) or stamp.links != 1 or stamp.size > 65536:
            raise StoreError(
                "RecoveryRequired", "expected a bounded regular ignore file"
            )
        with obs._fd(linux.open_at(fd, name, linux.REGULAR)) as opened:
            obs._same(obs._stamp(os.fstat(opened)), stamp, file)
            data = b"".join(obs._feeds(opened, stamp.size, file))
            obs._same(obs._stamp(os.fstat(opened)), stamp, file)
        with obs._fd(linux.open_at(fd, name, linux.PIN)) as member:
            obs._same(obs._stamp(os.fstat(member)), stamp, file)
        evidence.append((file, stamp))
    try:
        return parse_rules(path, data)
    except IgnoreSyntax as error:
        raise StoreError(
            "RecoveryRequired",
            f"{os.fsdecode(b'/'.join(file))}:{error.line}: {error}",
        ) from error


def _walk(
    root: int,
    path: obs.RawPath,
    directory_if_missing: bool,
    protected: frozenset[obs.NativeIdentity],
) -> tuple[IgnoreExplanation, tuple[tuple[obs.RawPath, obs.NativeStamp | None], ...]]:
    rules: tuple[IgnoreRule, ...] = ()
    evidence: list[tuple[obs.RawPath, obs.NativeStamp | None]] = []
    parent = root
    device = os.fstat(root).st_dev
    budget = IgnoreBudget()
    with ExitStack() as opened:
        for index, name in enumerate(path):
            prefix = path[:index]
            current = (*prefix, name)
            if name in obs._RESERVED or (index == 0 and name == b".git"):
                return IgnoreExplanation(True, current), tuple(evidence)
            parent_stamp = obs._stamp(os.fstat(parent))
            if parent_stamp.identity in protected:
                raise StoreError(
                    "RecoveryRequired", "ignore path overlaps private storage"
                )
            evidence.append((prefix, parent_stamp))
            rules += _rules(parent, prefix, evidence)
            try:
                pin = linux.open_at(parent, name, linux.PIN)
            except FileNotFoundError:
                if index + 1 != len(path):
                    raise ContentError(
                        Code.UNAVAILABLE, "an ancestor of the requested path is missing"
                    ) from None
                stamp = None
                is_directory = directory_if_missing
            else:
                with obs._fd(pin):
                    stamp = obs._stamp(os.fstat(pin))
                if stamp.device != device:
                    raise StoreError(
                        "RecoveryRequired", "ignore path crosses attachment filesystem"
                    )
                is_directory = stat.S_ISDIR(stamp.mode)
            evidence.append((current, stamp))
            rule = winner(rules, current, is_directory, budget)
            if rule is not None and (not rule.include or index + 1 == len(path)):
                return (
                    IgnoreExplanation(
                        not rule.include, current, (*rule.base, obs._IGNORE), rule.line
                    ),
                    tuple(evidence),
                )
            if index + 1 < len(path):
                if not is_directory:
                    raise ContentError(
                        Code.UNAVAILABLE, "ignore path ancestor is not a directory"
                    )
                assert stamp is not None
                parent = opened.enter_context(
                    obs._fd(linux.open_at(parent, name, linux.DIRECTORY))
                )
                obs._same(obs._stamp(os.fstat(parent)), stamp, current)
    return IgnoreExplanation(False), tuple(evidence)


def explain_ignore(
    attachment: AttachmentEvidence | None,
    path: obs.RawPath,
    protected: frozenset[obs.NativeIdentity],
    *,
    directory_if_missing: bool = False,
) -> IgnoreExplanation:
    if (
        attachment is None
        or attachment.phase is not RecordedPhase.ACTIVATION
        or attachment.seal is None
    ):
        raise StoreError(
            "RecoveryRequired", "ignore explanation needs an active attachment"
        )
    claim = attachment.claim
    root = b"/home/" + b"/".join((*claim.parent.components, claim.leaf))
    bind = _attachment_binding(claim, attachment.seal, root, protected)
    try:
        with bind() as first:
            result = _walk(first[-1], path, directory_if_missing, protected)
        with bind() as second:
            if _walk(second[-1], path, directory_if_missing, protected) != result:
                raise StoreError(
                    "Stale", "working path or ignore file changed during inspection"
                )
    except obs._Refusal as error:
        raise StoreError("RecoveryRequired", str(error)) from error
    return result[0]
