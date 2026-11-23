"""Qualify the point-in-time boundary for deriving backup history roots."""

import sqlite3
from contextlib import closing

from test_local_cli import REPO, SPACE, cmd, setup
from yeokcham import content
from yeokcham.copy_out_recovery_store import CopyOutRecoveryReader
from yeokcham.identities import SnapshotId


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
