"""Exchange an exact private Save through a recipient-bound encrypted carrier."""

import hashlib
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from . import cli_context, codec, content
from .archive_artifact import ArchiveArtifact, write_archive_artifact
from .archive_coverage import CiphertextId, _objects, _open_ciphertext
from .archive_crypto import AccountId, ArchiveBlobKind, ArchiveEpochId, ArchiveScope
from .archive_recovery_key import recover_epoch_key
from .detached_store import DetachedStore, SpaceState
from .errors import Code, ContentError, require
from .identities import CaptureId, RepositoryId, SnapshotId, StoredObjectId, WorkspaceId
from .object_files import StoreError, private_stat
from .observation import _fd
from .private_store import MAX_SEQUENCE
from .save_reference import SaveReference
from .signing_provider import ExternalEd25519Signer, verify_ed25519
from .snapshot_packet import SnapshotPacket, freeze_snapshot

_MANIFEST = b"yeokcham/private-save-exchange/v1"
_SIGNING = _MANIFEST + b"/origin\0"
_ORIGIN_KEY = b"ycpxorg1"


def _coordinate(saved: SaveReference) -> bytes:
    return (
        saved.repository.raw
        + saved.capture.workspace.raw
        + saved.capture.sequence.to_bytes(8, "big")
    )


def _account(source: RepositoryId, recipient: RepositoryId) -> AccountId:
    return AccountId(
        hashlib.sha256(_MANIFEST + b"/account\0" + source.raw + recipient.raw).digest()
    )


def transfer_scope(source: RepositoryId, recipient: RepositoryId) -> ArchiveScope:
    return ArchiveScope(
        _account(source, recipient),
        source,
        ArchiveEpochId(os.urandom(32)),
        ArchiveBlobKind.MANIFEST,
    )


@dataclass(frozen=True)
class Origin:
    source: SaveReference
    recipient: RepositoryId
    parent: int | None

    def wire(self) -> bytes:
        capture = self.source.capture
        return codec.encode(
            [
                1,
                self.recipient.raw,
                self.source.repository.raw,
                capture.workspace.raw,
                capture.sequence,
                self.source.state.raw,
                self.parent,
            ]
        )

    @classmethod
    def parse(cls, wire: bytes) -> "Origin":
        version, recipient, source, space, sequence, state, parent = content.array(
            codec.decode(wire, max_bytes=180, max_items=8, max_depth=2), 7
        )
        content.version(version)
        require(
            type(space) is bytes
            and len(space) == 16
            and type(sequence) is int
            and 0 <= sequence <= MAX_SEQUENCE
            and (parent is None or type(parent) is int and 0 <= parent < sequence),
            Code.INVALID_CONTENT,
            "invalid private Save ancestry",
        )
        assert type(space) is bytes and type(sequence) is int
        assert parent is None or type(parent) is int
        return cls(
            SaveReference(
                RepositoryId(content.reference(source)),
                CaptureId(WorkspaceId(space), sequence),
                SnapshotId(content.reference(state)),
            ),
            RepositoryId(content.reference(recipient)),
            parent,
        )


@dataclass(frozen=True)
class OriginProof:
    origin: Origin
    signer: bytes
    signature: bytes

    @property
    def request_key(self) -> bytes:
        return (
            _ORIGIN_KEY
            + _coordinate(self.origin.source)
            + self.signer
            + hashlib.sha256(self.signer + self.origin.wire()).digest()
        )

    @property
    def space(self) -> WorkspaceId:
        return _detached_space(self.origin.source)

    def evidence(self) -> bytes:
        return codec.encode([self.origin.wire(), self.signature])

    @classmethod
    def verify(
        cls, wire: codec.Value, signature: codec.Value, signer: bytes
    ) -> "OriginProof":
        if type(wire) is not bytes or type(signature) is not bytes:
            raise ContentError(
                Code.INVALID_ENCODING, "invalid private Save origin proof"
            )
        verify_ed25519(signer, _SIGNING + wire, signature)
        return cls(Origin.parse(wire), signer, signature)


def _detached_space(source: SaveReference) -> WorkspaceId:
    return WorkspaceId(
        hashlib.sha256(_MANIFEST + b"/space\0" + _coordinate(source)).digest()[:16]
    )


def freeze_save(
    store: DetachedStore, source: SaveReference, recipient: RepositoryId
) -> tuple[Origin, SnapshotPacket]:
    require(
        source.repository == store.repository,
        Code.INTEGRITY,
        "Save names a different local repository",
    )
    with store._reader(), store._connection() as db:
        saved = store._capture(db, source.capture)
        require(
            saved.snapshot == source.state,
            Code.INTEGRITY,
            "reference differs from the retained Save",
        )
        parent = None if saved.parent is None else saved.parent.sequence
        return Origin(source, recipient, parent), freeze_snapshot(
            source.state, store._files.read_frame
        )


def export_save(
    destination: Path,
    scope: ArchiveScope,
    origin: Origin,
    packet: SnapshotPacket,
    recovery_key: bytes,
    signer: ExternalEd25519Signer,
) -> None:
    def manifest(seal: Callable[[ArchiveBlobKind, bytes], bytes]) -> bytes:
        wire = origin.wire()
        signature = signer.sign_exact(_SIGNING + wire)
        inventory: list[codec.Value] = [
            [identity.raw, seal(ArchiveBlobKind.OBJECT, frame)]
            for identity, frame in packet.objects
        ]
        return codec.encode([_MANIFEST, wire, signature, inventory])

    write_archive_artifact(destination, scope, 0, recovery_key, signer, manifest)


def verify_transfer(
    artifact: ArchiveArtifact,
    *,
    manifest: CiphertextId,
    recipient: RepositoryId,
    signer: bytes,
    load_key: Callable[[ArchiveScope], bytes],
) -> tuple[OriginProof, SnapshotPacket]:
    completion = artifact.completion
    scope = completion.scope
    require(
        completion.manifest == manifest,
        Code.INTEGRITY,
        "transfer differs from the pinned manifest",
    )
    verify_ed25519(signer, completion.signing_bytes(), artifact.signature)
    require(
        completion.generation == 0
        and scope.account == _account(scope.repository, recipient),
        Code.INTEGRITY,
        "transfer is addressed to a different private repository",
    )
    recovery_scope = replace(scope, kind=ArchiveBlobKind.RECOVERY_KEY)
    key = recover_epoch_key(recovery_scope, load_key(recovery_scope), artifact.wrapped)
    payload = _open_ciphertext(
        scope,
        key,
        ArchiveBlobKind.MANIFEST,
        manifest,
        lambda _: artifact.encrypted_manifest,
    )
    version, wire, signature, entries = content.array(
        codec.decode(payload, max_items=98312, max_depth=4), 4
    )
    require(
        version == _MANIFEST, Code.UNSUPPORTED, "unknown private Save transfer format"
    )
    proof = OriginProof.verify(wire, signature, signer)
    require(
        proof.origin.source.repository == scope.repository
        and proof.origin.recipient == recipient,
        Code.INTEGRITY,
        "private Save origin or recipient differs from the authenticated scope",
    )
    inventory = _objects(entries)

    def read(identity: StoredObjectId) -> bytes | None:
        address = inventory.get(identity)
        return (
            None
            if address is None
            else _open_ciphertext(
                scope, key, ArchiveBlobKind.OBJECT, address, artifact.read
            )
        )

    packet = freeze_snapshot(proof.origin.source.state, read)
    require(
        len(packet.objects) == len(inventory),
        Code.INVALID_CONTENT,
        "transfer contains objects outside the selected Save",
    )
    return proof, packet


def _evidence(
    store: DetachedStore, digest: bytes, *, proof: OriginProof | None = None
) -> bytes:
    folder = store.path.parent / "private-save-origins"
    name = digest.hex().encode("ascii")
    if proof is not None:
        cli_context._private_directory(folder)
    with _fd(os.open(folder, cli_context._DIRECTORY)) as directory:
        private_stat(directory, directory=True)
        if proof is not None:
            cli_context._publish_locator(directory, name, proof.evidence())
            os.fsync(directory)
        return cli_context._read_small(directory, name, private=True)


def install_save(
    store: DetachedStore, proof: OriginProof, packet: SnapshotPacket
) -> SaveReference:
    source = proof.origin.source
    require(
        store.repository == proof.origin.recipient and packet.state == source.state,
        Code.INTEGRITY,
        "verified transfer inputs differ",
    )
    space, key = proof.space, proof.request_key
    expected = SpaceState(space, 0, None, 0)
    with store._writer(space):
        wire, signature = content.array(
            codec.decode(
                _evidence(store, key[-32:], proof=proof), max_items=3, max_depth=2
            ),
            2,
        )
        retained = OriginProof.verify(wire, signature, proof.signer)
        require(
            retained.request_key == key,
            Code.INTEGRITY,
            "stored private Save evidence differs",
        )
        with store._transaction("pending") as db:
            if (
                db.execute("SELECT 1 FROM space WHERE id=?", (space.raw,)).fetchone()
                is None
            ):
                db.execute("INSERT INTO space(id) VALUES(?)", (space.raw,))
                store._insert_pending(db, expected, key, packet.state)
            elif store._request(db, space, key) is None:
                raise StoreError(
                    "RequestMismatch",
                    "this private Save origin is already claimed by another import",
                )
        saved = store._append_capture_locked(
            space, packet.state, dict(packet.objects).get, expected=expected, key=key
        )
    return SaveReference(store.repository, saved.capture, saved.snapshot)


def origin_of(
    store: DetachedStore, reference: SaveReference
) -> tuple[SaveReference, bytes, OriginProof | None]:
    require(
        reference.repository == store.repository,
        Code.INTEGRITY,
        "Save names a different local repository",
    )
    with store._reader(), store._connection() as db:
        row = db.execute(
            "SELECT snapshot,key FROM save WHERE space=? AND seq=?",
            (reference.capture.workspace.raw, reference.capture.sequence),
        ).fetchone()
        require(row is not None, Code.UNAVAILABLE, "missing exact Save")
        assert row is not None
        snapshot, key = row
        require(
            snapshot == reference.state.raw,
            Code.INTEGRITY,
            "reference differs from the retained Save",
        )
    require(
        reference.capture.sequence == 0
        and key.startswith(_ORIGIN_KEY)
        and len(key) == 128,
        Code.UNAVAILABLE,
        "this Save has no private transfer origin",
    )
    source = SaveReference(
        RepositoryId(key[8:40]),
        CaptureId(WorkspaceId(key[40:56]), int.from_bytes(key[56:64], "big")),
        reference.state,
    )
    require(
        reference.capture.workspace == _detached_space(source),
        Code.INTEGRITY,
        "retained private Save origin differs from its Space",
    )
    signer = key[64:96]
    try:
        raw = _evidence(store, key[-32:])
    except FileNotFoundError:
        return source, signer, None
    wire, signature = content.array(codec.decode(raw, max_items=3, max_depth=2), 2)
    proof = OriginProof.verify(wire, signature, signer)
    require(
        proof.request_key == key
        and proof.origin.source == source
        and proof.origin.recipient == store.repository,
        Code.INTEGRITY,
        "retained private Save origin proof differs",
    )
    return source, signer, proof
