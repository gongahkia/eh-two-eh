"""Prove readback of the complete retained Save closure from encrypted bytes."""

import hashlib
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from ed25519_fixture import external_signer
from test_local_cli import REPO, SPACE, cmd, setup
from yeokcham import codec, content
from yeokcham.archive_coverage import (
    ArchivedSave,
    ArchiveHistory,
    CiphertextId,
    MetadataDigest,
    verify_history_coverage,
    walk_segmented_objects,
)
from yeokcham.archive_crypto import (
    AccountId,
    ArchiveBlobKind,
    ArchiveEpochId,
    ArchiveScope,
    seal_archive_blob,
)
from yeokcham.archive_receipt import (
    ArchiveCompletion,
    verify_completed_history_coverage,
)
from yeokcham.archive_recovery_key import wrap_epoch_key
from yeokcham.copy_out_recovery_store import CopyOutRecoveryReader
from yeokcham.errors import ContentError
from yeokcham.identities import CaptureId, SnapshotId, TreeId, WorkspaceId
from yeokcham.snapshot_packet import freeze_snapshot


def _identifier(data):
    return CiphertextId(hashlib.sha256(data).digest())


def test_segmented_history_verifies_shared_content_once_per_walk(monkeypatch):
    frames = {}

    def put(raw):
        identity = codec.object_id(raw)
        frames[identity] = raw
        return identity

    data = b"same file in two Saves\x00" * 4096
    binary = content.write_content((data,), frames.__setitem__, expected_size=len(data))
    roots = []
    for name in (b"earliest.bin", b"renamed.bin"):
        tree = put(
            content.encode_tree((content.File(name, content.Mode.REGULAR, binary),))
        )
        roots.append(SnapshotId(put(content.encode_snapshot(TreeId(tree.raw))).raw))
    visits = []
    chunked = []
    original_chunk_bytes = content.chunk_bytes

    def track_chunking(feeds):
        chunked.append(True)
        return original_chunk_bytes(feeds)

    monkeypatch.setattr(content, "chunk_bytes", track_chunking)
    footprint, seen = walk_segmented_objects(
        tuple(roots), frames.get, lambda ref, _: visits.append(ref)
    )
    assert len(chunked) == 1
    assert footprint.objects == len(frames) == len(visits)
    assert seen == frames.keys()
    assert footprint.unique_bytes == sum(map(len, frames.values()))

    # A new pass must actually obtain each chunk again, even with the same roots.
    missing = next(
        ref for ref, raw in frames.items() if codec.unpack(raw, ref).kind == 13
    )
    del frames[missing]
    with pytest.raises(ContentError, match="missing object"):
        walk_segmented_objects(tuple(roots), frames.get, lambda *_: None)


def test_archive_readback_requires_acknowledged_metadata_and_every_save(tmp_path):
    store, work, _ = setup(tmp_path)
    member = work / "private"
    for value in (b"only in the old Save", b"newer bytes"):
        member.write_bytes(value)
        cmd(store, "save", SPACE.hex(), "--key", value.decode("ascii"))
    scope = ArchiveScope(
        AccountId(b"a" * 32), REPO, ArchiveEpochId(b"e" * 32), ArchiveBlobKind.MANIFEST
    )
    key = os.urandom(32)
    encrypted = {}

    def add(kind, data):
        envelope = seal_archive_blob(replace(scope, kind=kind), key, data)
        identity = _identifier(envelope)
        encrypted[identity] = envelope
        return identity.raw

    with (
        CopyOutRecoveryReader.open(store, REPO) as reader,
        closing(sqlite3.connect(":memory:", autocommit=True)) as backup,
    ):
        metadata = reader._metadata
        with metadata._reader():
            with metadata._connection() as source:
                source.backup(backup)
            rows = backup.execute(
                "SELECT space,seq,snapshot FROM save ORDER BY space,seq"
            ).fetchall()
            image = backup.serialize()
            objects = {}
            for _, _, raw in rows:
                state = freeze_snapshot(SnapshotId(raw), metadata._files.read)
                for identity, material in state.objects:
                    if identity not in objects:
                        objects[identity] = add(ArchiveBlobKind.OBJECT, material)
            metadata_ref = add(ArchiveBlobKind.INDEX, image)
    digest = MetadataDigest(hashlib.sha256(image).digest())
    expected = ArchiveHistory(
        digest,
        tuple(
            ArchivedSave(CaptureId(WorkspaceId(space), seq), SnapshotId(raw))
            for space, seq, raw in rows
        ),
    )
    wire_rows = [list(row) for row in rows]
    inventory = [
        [obj.raw, ref]
        for obj, ref in sorted(objects.items(), key=lambda item: item[0].raw)
    ]

    def seal(saves=wire_rows, entries=inventory, meta=metadata_ref):
        return seal_archive_blob(
            scope, key, codec.encode([1, digest.raw, meta, saves, entries])
        )

    manifest = seal()
    ack = _identifier(manifest)

    def check(candidate=manifest, acknowledged=ack, blobs=encrypted):
        return verify_history_coverage(
            scope=scope,
            key=key,
            expected=expected,
            acknowledged_manifest=acknowledged,
            encrypted_manifest=candidate,
            read=blobs.get,
        )

    covered = check()
    assert covered.history == expected and covered.objects == len(objects)
    signer = external_signer(tmp_path / "archive-receipt.pem")
    completion = ArchiveCompletion(scope, 5, ack)
    signature = signer.sign_exact(completion.signing_bytes())

    def check_completion(sig=signature, blobs=encrypted):
        return verify_completed_history_coverage(
            expected_completion=completion,
            trusted_receipt_key=signer.public_key,
            signature=sig,
            key=key,
            expected=expected,
            encrypted_manifest=manifest,
            read=blobs.get,
        )

    assert check_completion() == covered
    for wrong_receipt in (
        replace(completion, generation=4),
        replace(completion, manifest=_identifier(seal())),
        replace(completion, scope=replace(scope, account=AccountId(b"b" * 32))),
        replace(completion, scope=replace(scope, epoch=ArchiveEpochId(b"f" * 32))),
    ):
        with pytest.raises(ContentError, match="signature did not verify"):
            check_completion(signer.sign_exact(wrong_receipt.signing_bytes()))
    missing = dict(encrypted)
    del missing[CiphertextId(metadata_ref)]
    with pytest.raises(ContentError, match="missing exact archive ciphertext"):
        check_completion(blobs=missing)
    with pytest.raises(ContentError, match="acknowledged identity"):
        check(seal())
    wrong_history = seal(saves=wire_rows[1:])
    with pytest.raises(ContentError, match="history differs"):
        check(wrong_history, _identifier(wrong_history))
    old_only = CiphertextId(
        objects[next(obj for obj in objects if obj.raw == rows[0][2])]
    )
    for removed in (old_only, CiphertextId(metadata_ref)):
        with pytest.raises(ContentError, match="missing exact archive ciphertext"):
            check(
                blobs={
                    identity: raw
                    for identity, raw in encrypted.items()
                    if identity != removed
                }
            )
    with pytest.raises(ContentError, match="ciphertext identity differs"):
        check(blobs=encrypted | {old_only: encrypted[old_only][:-1]})
    wrong_metadata = seal(meta=add(ArchiveBlobKind.INDEX, b"other metadata image"))
    with pytest.raises(ContentError, match="metadata differs"):
        check(wrong_metadata, _identifier(wrong_metadata))
    extra = [bytes(32), add(ArchiveBlobKind.OBJECT, b"unrelated")]
    too_many = seal(entries=[extra, *inventory])
    with pytest.raises(ContentError, match="unrelated"):
        check(too_many, _identifier(too_many))

    transfer = tmp_path / "recipient"
    transfer.mkdir()
    recovery_key = os.urandom(32)
    (transfer / "wrapped").write_bytes(
        wrap_epoch_key(
            replace(scope, kind=ArchiveBlobKind.RECOVERY_KEY), recovery_key, key
        )
    )
    (transfer / "manifest").write_bytes(manifest)
    (transfer / "expected").write_bytes(
        codec.encode(
            [
                scope.account.raw,
                scope.repository.raw,
                scope.epoch.raw,
                completion.generation,
                ack.raw,
                signer.public_key,
                signature,
                digest.raw,
                wire_rows,
            ]
        )
    )
    expected_blobs = {CiphertextId(ref) for _, ref in inventory}
    expected_blobs.add(CiphertextId(metadata_ref))
    for identity in expected_blobs:
        (transfer / identity.hex()).write_bytes(encrypted[identity])
    # Run the recipient from the encrypted artifact directory with a separate fixture key.
    reopened = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import sys
from pathlib import Path
from yeokcham import codec, content
from yeokcham.archive_coverage import ArchivedSave, ArchiveHistory, CiphertextId, MetadataDigest
from yeokcham.archive_crypto import AccountId, ArchiveBlobKind, ArchiveEpochId, ArchiveScope
from yeokcham.archive_receipt import ArchiveCompletion, recover_archived_save
from yeokcham.identities import CaptureId, RepositoryId, SnapshotId, WorkspaceId

account, repo, epoch, generation, manifest, signer, signature, digest, rows = codec.decode(
    Path("expected").read_bytes()
)
scope = ArchiveScope(AccountId(account), RepositoryId(repo), ArchiveEpochId(epoch),
                     ArchiveBlobKind.MANIFEST)
history = ArchiveHistory(MetadataDigest(digest), tuple(
    ArchivedSave(CaptureId(WorkspaceId(space), seq), SnapshotId(snapshot))
    for space, seq, snapshot in rows
))
packet = recover_archived_save(
    capture=history.saves[0].capture,
    expected_completion=ArchiveCompletion(scope, generation, CiphertextId(manifest)),
    trusted_receipt_key=signer, signature=signature, expected=history,
    recovery_key=sys.stdin.buffer.read(), wrapped_key=Path("wrapped").read_bytes(),
    encrypted_manifest=Path("manifest").read_bytes(),
    read=lambda identity: Path(identity.hex()).read_bytes(),
)
assert packet.state == history.saves[0].state
tree = content.Verifier(dict(packet.objects).get).snapshot(packet.state)
assert set(tree) == {(b"private",)}
sys.stdout.buffer.write(tree[(b"private",)].data)
""",
        ],
        cwd=transfer,
        env=os.environ | {"PYTHONPATH": str(Path(codec.__file__).resolve().parents[1])},
        input=recovery_key,
        capture_output=True,
        check=False,
        timeout=20,
    )
    assert reopened.returncode == 0, reopened.stderr
    assert reopened.stdout == b"only in the old Save"
