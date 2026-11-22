"""Continue a confirmed Restore safety State generation in action order."""

from pathlib import Path
from typing import Self

from . import restore_safety_moves_schema
from .identities import RepositoryId
from .restore_safety_action_store import (
    _ACK,
    _STARTS,
    RestoreSafetyActionReader,
    RestoreSafetyActionStore,
    _SafetyActionReaderMetadata,
    _SafetyActionWriterMetadata,
)


class _SafetyMovesReaderMetadata(_SafetyActionReaderMetadata):
    profile = restore_safety_moves_schema.PROFILE
    _marker_prefix = restore_safety_moves_schema.MARKER
    _expected_schema = staticmethod(restore_safety_moves_schema.expected_schema)


class _SafetyMovesWriterMetadata(_SafetyActionWriterMetadata):
    profile = restore_safety_moves_schema.PROFILE
    _marker_prefix = restore_safety_moves_schema.MARKER
    _expected_schema = staticmethod(restore_safety_moves_schema.expected_schema)
    _install_schema = staticmethod(restore_safety_moves_schema.install)


class RestoreSafetyMovesReader(RestoreSafetyActionReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _SafetyMovesReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )


class RestoreSafetyMovesStore(RestoreSafetyActionStore):
    _ordered_safety_actions = True
    _safety_starts = (*_STARTS, _ACK)

    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _SafetyMovesWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(_SafetyMovesWriterMetadata.open(path, repository, timeout=timeout))
