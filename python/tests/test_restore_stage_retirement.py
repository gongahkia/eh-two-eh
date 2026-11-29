"""Verify archive-backed retirement and refusal to remove unverified files."""

import hashlib
import multiprocessing
import os
import signal
from dataclasses import replace

import pytest
from ed25519_fixture import external_signer
from test_restore_executor_qualification import REPO, SPACE, attached, stage
from yeokcham import codec
from yeokcham.archive_coverage import CiphertextId
from yeokcham.archive_crypto import (
    AccountId,
    ArchiveBlobKind,
    ArchiveEpochId,
    ArchiveScope,
    seal_archive_blob,
)
from yeokcham.archive_workflow_store import ArchiveWorkflowStore
from yeokcham.errors import ContentError
from yeokcham.object_files import StoreError
from yeokcham.restore_stage_retirement import retire_restore_stage


def test_stage_retirement_requires_exact_readable_done_backup_and_retries(tmp_path):
    signer = external_signer(tmp_path / "receipt.pem")
    scope = ArchiveScope(
        AccountId(b"a" * 32), REPO, ArchiveEpochId(b"e" * 32), ArchiveBlobKind.MANIFEST
    )
    epoch_key = os.urandom(32)

    def archive(store, key):
        prepared = store.prepare_archive(key, scope, signer.public_key)
        blobs = {}

        def seal(kind, raw):
            encrypted = seal_archive_blob(replace(scope, kind=kind), epoch_key, raw)
            identity = CiphertextId(hashlib.sha256(encrypted).digest())
            blobs[identity] = encrypted
            return identity.raw

        index = seal(ArchiveBlobKind.INDEX, store.read_archive_image(key))
        frames = store.read_archive_objects(key)
        manifest = CiphertextId(
            seal(
                ArchiveBlobKind.MANIFEST,
                codec.encode(
                    [
                        2,
                        prepared.history.metadata_digest.raw,
                        index,
                        [
                            [
                                item.capture.workspace.raw,
                                item.capture.sequence,
                                item.state.raw,
                            ]
                            for item in prepared.history.saves
                        ],
                        [
                            [
                                identity.raw,
                                seal(ArchiveBlobKind.OBJECT, frames[identity]),
                            ]
                            for identity in sorted(frames, key=lambda item: item.raw)
                        ],
                    ]
                ),
            )
        )
        completion = store.begin_archive_upload(key, manifest)
        store.complete_archive(
            key,
            epoch_key=epoch_key,
            encrypted_manifest=blobs[manifest],
            signature=signer.sign_exact(completion.signing_bytes()),
            read=blobs.get,
        )
        return manifest, {
            "archive_key": key,
            "epoch_key": epoch_key,
            "encrypted_manifest": blobs[manifest],
            "read": blobs.get,
        }

    def interrupt(path, key, event, options):
        def worker():
            def cut(current):
                if current == event:
                    os.kill(os.getpid(), signal.SIGKILL)

            with ArchiveWorkflowStore.open(path, REPO) as writer:
                writer._metadata.fault = cut
                retire_restore_stage(writer, SPACE, key=key, **options)

        child = multiprocessing.get_context("fork").Process(target=worker)
        child.start()
        child.join(30)
        if child.is_alive():
            child.kill()
            child.join(5)
            pytest.fail("retirement subprocess timed out")
        assert child.exitcode == -signal.SIGKILL

    with attached(tmp_path / "source", store_type=ArchiveWorkflowStore) as (
        store,
        path,
        work,
        attachment,
    ):
        member = work / "file"
        member.write_bytes(b"target")
        target = store.save_attached(SPACE, b"target")
        member.write_bytes(b"displaced file")
        folder = work / "tree"
        folder.mkdir()
        (folder / "keep").write_bytes(b"displaced subtree")
        (folder / "link").symlink_to("keep")
        store.save_attached(SPACE, b"working")
        restore = stage(store, path, work, attachment, target)
        restore.prepare()
        serial = restore.apply_all()
        _, old = archive(store, b"before Done")
        restore.materialize(serial)
        restore.commit(serial + 1)
        done = restore.complete(serial + 2)
        assert done.receipt is not None
        member.write_bytes(b"new work after Done")
        after = store.save_attached(SPACE, b"after Done")
        manifest, settings = archive(store, b"backup")
        with pytest.raises(ContentError, match="lacks the exact Done stage"):
            retire_restore_stage(store, SPACE, key=restore.key, **old)
        with pytest.raises(ValueError, match="quiescence"):
            retire_restore_stage(store, SPACE, key=restore.key, purge=True, **settings)
        with pytest.raises(StoreError, match="requires a quarantined stage"):
            retire_restore_stage(
                store, SPACE, key=restore.key, purge=True, quiesced=True, **settings
            )

        root = restore.slots
        entry = root / "0"
        entry.write_bytes(b"later edits outside the archived State")
        with pytest.raises(StoreError, match="differs from the archived State"):
            retire_restore_stage(store, SPACE, key=restore.key, **settings)
        assert entry.read_bytes() == b"later edits outside the archived State"
        entry.write_bytes(b"displaced file")
        inode = root.stat().st_ino

        interrupt(path, restore.key, "restore-stage-quarantined", settings)
        retired = root.with_name(f"retired-{manifest.hex()}")
        assert retired.stat().st_ino == inode
        assert (retired / "1" / "link").readlink().as_posix() == "keep"
        assert not root.exists()

    purge = settings | {"purge": True, "quiesced": True}
    with ArchiveWorkflowStore.open(path, REPO) as store:
        result = retire_restore_stage(store, SPACE, key=restore.key, **settings)
        assert result.status == "Quarantined"
        with pytest.raises(ContentError, match="missing exact archive ciphertext"):
            retire_restore_stage(
                store, SPACE, key=restore.key, **(purge | {"read": lambda _: None})
            )
        assert (retired / "0").read_bytes() == b"displaced file"

        tombstone = root.with_name(f"purging-{manifest.hex()}")
        interrupt(path, restore.key, "restore-stage-purge-authorized", purge)
        assert (tombstone / "0").read_bytes() == b"displaced file"
        assert (tombstone / "1" / "keep").read_bytes() == b"displaced subtree"
        interrupt(path, restore.key, "restore-stage-member-purged", purge)
        assert tombstone.stat().st_ino == inode
        assert 0 < len(list(tombstone.rglob("*"))) < 4

    with ArchiveWorkflowStore.open(path, REPO) as store:
        foreign = tombstone / "unverified"
        foreign.write_bytes(b"outside cleanup authority")
        with pytest.raises(StoreError, match="member changed"):
            retire_restore_stage(store, SPACE, key=restore.key, **purge)
        assert foreign.read_bytes() == b"outside cleanup authority"
        foreign.unlink()
        result = retire_restore_stage(store, SPACE, key=restore.key, **purge)
        assert (
            result.status == "Purged" and result.retained == done.receipt.retained_state
        )
        assert retire_restore_stage(store, SPACE, key=restore.key, **purge) == result
        assert list(tombstone.iterdir()) == [] and tombstone.stat().st_ino == inode
        assert member.read_bytes() == b"new work after Done"
        assert store.workspace(SPACE).cursor == after.capture
        assert (
            store.complete_restore(SPACE, key=restore.key, expected_serial=serial + 2)
            == done
        )
