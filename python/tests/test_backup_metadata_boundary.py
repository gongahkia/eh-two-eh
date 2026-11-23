"""Qualify the point-in-time boundary for deriving backup history roots."""

import sqlite3
from contextlib import closing
from dataclasses import replace

from test_local_cli import REPO, SPACE, cmd, setup
from yeokcham import codec, content
from yeokcham.archive_crypto import (
    AccountId,
    ArchiveBlobKind,
    ArchiveEpochId,
    ArchiveScope,
    open_archive_blob,
    seal_archive_blob,
)
from yeokcham.copy_out_recovery_store import CopyOutRecoveryReader
from yeokcham.identities import SnapshotId, StoredObjectId
from yeokcham.snapshot_packet import (
    SnapshotPacket,
    freeze_snapshot,
    verify_snapshot_packet,
)


def test_completed_backup_keeps_its_roots_when_a_new_save_commits(tmp_path):
    private, work, _ = setup(tmp_path)
    path = work / "feature"
    path.write_bytes(b"retained in the metadata snapshot")
    old = cmd(private, "save", SPACE.hex(), "--key", "old")
    with (
        CopyOutRecoveryReader.open(private, REPO) as reader,
        closing(sqlite3.connect(":memory:", autocommit=True)) as destination,
    ):
        metadata = reader._metadata
        with metadata._reader():
            with metadata._connection() as source:
                source.backup(destination)

            # The backup has finished copying. A normal writer can advance
            # while the shared publication gate still protects object reads.
            path.write_bytes(b"committed after the metadata snapshot")
            new = cmd(private, "save", SPACE.hex(), "--key", "new")
            assert new["state"] != old["state"]
            assert reader.workspace(SPACE).cursor.sequence == new["save"]

            cursor = destination.execute(
                "SELECT cursor FROM space WHERE id=?", (SPACE.raw,)
            ).fetchone()
            assert cursor == (old["save"],)
            roots = destination.execute(
                "SELECT snapshot FROM root WHERE space=? ORDER BY key", (SPACE.raw,)
            ).fetchall()
            assert roots == [(bytes.fromhex(old["state"]),)]
            for (root,) in roots:
                entries = content.Verifier(metadata._files.read).snapshot(
                    SnapshotId(root), max_file_bytes=100
                )
                assert (
                    entries[(b"feature",)].data == b"retained in the metadata snapshot"
                )


def test_disconnected_fixture_recovers_exact_encrypted_history_root(tmp_path):
    private, work, _ = setup(tmp_path)
    file = work / "private"
    file.write_bytes(b"archived history")
    old = cmd(private, "save", SPACE.hex(), "--key", "old")
    origin = SnapshotId.from_hex(old["state"])
    scope = ArchiveScope(
        AccountId(b"a" * 32), REPO, ArchiveEpochId(b"e" * 32), ArchiveBlobKind.INDEX
    )
    object_scope = replace(scope, kind=ArchiveBlobKind.OBJECT)
    epoch_key = bytes(range(32))
    with CopyOutRecoveryReader.open(private, REPO) as reader:
        metadata = reader._metadata
        with metadata._reader():
            packet = freeze_snapshot(origin, metadata._files.read)
            encrypted_objects = tuple(
                seal_archive_blob(object_scope, epoch_key, raw)
                for _, raw in packet.objects
            )
            index = seal_archive_blob(
                scope,
                epoch_key,
                codec.encode(
                    [origin.raw, [identity.raw for identity, _ in packet.objects]]
                ),
            )
    file.write_bytes(b"later private bytes")
    current = cmd(private, "save", SPACE.hex(), "--key", "later")
    assert current["state"] != old["state"]

    # The destination receives ciphertext and a fixture key. Its verification
    # uses no source objects, paths or SQLite connection.
    raw_state, inventory = codec.decode(open_archive_blob(scope, epoch_key, index))
    recovered = SnapshotPacket(
        SnapshotId(raw_state),
        tuple(
            (
                StoredObjectId(identity),
                open_archive_blob(object_scope, epoch_key, envelope),
            )
            for identity, envelope in zip(inventory, encrypted_objects, strict=True)
        ),
    )
    result = verify_snapshot_packet(origin, recovered)
    entries = content.Verifier(dict(result.objects).get).snapshot(result.state)
    assert entries[(b"private",)].data == b"archived history"
    assert file.read_bytes() == b"later private bytes"
