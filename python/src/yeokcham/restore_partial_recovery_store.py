"""Replan a paused restore while retaining every earlier numbered Safety stage."""

from pathlib import Path
from typing import Self

from . import restore_partial_recovery_schema as schema
from .identities import RepositoryId
from .restore_safety_done_store import (
    RestoreSafetyDoneReader,
    RestoreSafetyDoneStore,
    _SafetyDoneReaderMetadata,
    _SafetyDoneWriterMetadata,
)


class _PartialRecoveryReaderMetadata(_SafetyDoneReaderMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _numbered_recovery = True


class _PartialRecoveryWriterMetadata(_SafetyDoneWriterMetadata):
    profile = schema.PROFILE
    _marker_prefix = schema.MARKER
    _expected_schema = staticmethod(schema.expected_schema)
    _install_schema = staticmethod(schema.install)
    _numbered_recovery = True


class RestorePartialRecoveryReader(RestoreSafetyDoneReader):
    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _PartialRecoveryReaderMetadata.open(
                path, repository, timeout=timeout, read_only=True
            )
        )


class RestorePartialRecoveryStore(RestoreSafetyDoneStore):
    @classmethod
    def initialize(
        cls, path: Path, repository: RepositoryId, *, timeout: float = 1
    ) -> Self:
        return cls(
            _PartialRecoveryWriterMetadata.initialize(path, repository, timeout=timeout)
        )

    @classmethod
    def open(cls, path: Path, repository: RepositoryId, *, timeout: float = 1) -> Self:
        return cls(
            _PartialRecoveryWriterMetadata.open(path, repository, timeout=timeout)
        )
