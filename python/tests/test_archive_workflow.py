"""Qualify backup-destination pins, receipt readback and durable archive replay."""

import hashlib
import os
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from ed25519_fixture import authority_epoch, external_signer
from test_public_projection import state
from test_restore_executor_qualification import REPO, SPACE, attached, stage
from yeokcham import codec, content
from yeokcham.acceptance_reference import AcceptanceIntent
from yeokcham.archive_coverage import CiphertextId
from yeokcham.archive_crypto import (
    AccountId,
    ArchiveBlobKind,
    ArchiveEpochId,
    ArchiveScope,
    seal_archive_blob,
)
from yeokcham.archive_install import (
    ArchivedPeerHistory,
    _read_image,
    install_archive_history,
)
from yeokcham.archive_receipt import recover_archive_objects, recover_archived_restore
from yeokcham.archive_recovery_key import provision_recovery_key, wrap_epoch_key
from yeokcham.archive_workflow_store import ArchiveWorkflowStore
from yeokcham.authority_bundle import verify_authority_bundle
from yeokcham.candidate_reference import BasisKind, TopicId, VerifiedBasis
from yeokcham.detached_reclaim import plan_reclamation
from yeokcham.detached_store import DetachedStore
from yeokcham.errors import ContentError
from yeokcham.governed_workflow_store import GovernedWorkflowStore
from yeokcham.identities import RecordId, StoredObjectId
from yeokcham.object_files import StoreError
from yeokcham.observation import _fd
from yeokcham.public_projection import Selection
from yeokcham.restore_operation_progress import RestoreOperationId
from yeokcham.review_policy import PrincipalId
from yeokcham.review_reference import ReviewRoster
from yeokcham.review_workflow_store import RequiredReview
from yeokcham.snapshot_packet import freeze_snapshot


def test_archive_install_refuses_pending_state_outside_verified_coverage(tmp_path):
    signer = external_signer(tmp_path / "receipt.pem")
    scope = ArchiveScope(
        AccountId(b"a" * 32), REPO, ArchiveEpochId(b"e" * 32), ArchiveBlobKind.MANIFEST
    )
    with attached(tmp_path / "repo", store_type=ArchiveWorkflowStore) as (
        store,
        _,
        work,
        _,
    ):
        member = work / "member"
        member.write_bytes(b"completed state")
        store.save_attached(SPACE, b"completed")
        member.write_bytes(b"still private and pending")

        def cut(event):
            if event == "pending-committed":
                raise RuntimeError("interrupted")

        store._metadata.fault = cut
        with pytest.raises(RuntimeError, match="interrupted"):
            store.save_attached(SPACE, b"pending")
        store._metadata.fault = None
        archive = store.prepare_archive(b"archive", scope, signer.public_key)
        image = store.read_archive_image(b"archive")
        with pytest.raises(ContentError, match="outside verified archive coverage"):
            _read_image(image, REPO, archive.history)
        assert member.read_bytes() == b"still private and pending"


@pytest.mark.parametrize("retain_stage", [False, True])
def test_managed_archive_recovers_verified_pending_and_bound_stage_bytes(
    tmp_path, retain_stage
):
    signer = external_signer(tmp_path / "receipt.pem")
    scope = ArchiveScope(
        AccountId(b"a" * 32), REPO, ArchiveEpochId(b"e" * 32), ArchiveBlobKind.MANIFEST
    )
    epoch_key = os.urandom(32)
    recovery_scope = replace(scope, kind=ArchiveBlobKind.RECOVERY_KEY)
    offline = tmp_path / "offline"
    offline.mkdir(mode=0o700)
    with _fd(os.open(offline, os.O_RDONLY | os.O_DIRECTORY)) as directory:
        recovery_key = provision_recovery_key(directory, b"archive-key", recovery_scope)
    with attached(tmp_path / "source", store_type=ArchiveWorkflowStore) as (
        store,
        path,
        work,
        attachment,
    ):
        member = work / "member"
        member.write_bytes(b"acknowledged")
        target = store.save_attached(SPACE, b"target")
        member.write_bytes(b"durable but pending")

        def cut(event):
            if event == "objects-durable":
                raise RuntimeError("stopped before Save commit")

        store._metadata.fault = cut
        with pytest.raises(RuntimeError, match="before Save commit"):
            store.save_attached(SPACE, b"pending")
        store._metadata.fault = None
        request = store._metadata.inspect_request(SPACE, b"pending")
        assert request.state == "pending" and request.snapshot != target.snapshot
        if retain_stage:
            member.write_bytes(b"displaced native bytes")
            restore = stage(store, path, work, attachment, target)
            restore.prepare()
            serial = restore.apply_all()
            paused = store.cancel_restore(
                SPACE, key=restore.key, expected_serial=serial
            )
            draft = store.prepare_recovery(
                SPACE, key=restore.key, expected_serial=paused.operation.progress.serial
            )
            native = restore.slots / "0"
            inode = native.stat().st_ino
        key = b"managed archive"
        prepared = store.prepare_archive(key, scope, signer.public_key)
        image = store.read_archive_image(key)
        frames = store.read_archive_objects(key)
        assert StoredObjectId(request.snapshot.raw) in frames
        assert (
            StoredObjectId(prepared.image.raw)
            not in plan_reclamation(store._metadata).unreachable
        )
        encrypted = {}

        def seal(kind, raw):
            envelope = seal_archive_blob(replace(scope, kind=kind), epoch_key, raw)
            identity = CiphertextId(hashlib.sha256(envelope).digest())
            encrypted[identity] = envelope
            return identity

        metadata = seal(ArchiveBlobKind.INDEX, image)
        contents = [
            [identity.raw, seal(ArchiveBlobKind.OBJECT, data).raw]
            for identity, data in sorted(frames.items(), key=lambda item: item[0].raw)
        ]
        manifest = seal(
            ArchiveBlobKind.MANIFEST,
            codec.encode(
                [
                    2,
                    prepared.history.metadata_digest.raw,
                    metadata.raw,
                    [[SPACE.raw, target.capture.sequence, target.snapshot.raw]],
                    contents,
                ]
            ),
        )
        completion = store.begin_archive_upload(key, manifest)
        signature = signer.sign_exact(completion.signing_bytes())
        assert store.complete_archive(
            key,
            signature=signature,
            epoch_key=epoch_key,
            encrypted_manifest=encrypted[manifest],
            read=encrypted.get,
        ).objects == len(frames)
        if retain_stage:
            assert native.stat().st_ino == inode
            assert native.read_bytes() == b"displaced native bytes"

    settings = {
        "expected_completion": completion,
        "trusted_receipt_key": signer.public_key,
        "signature": signature,
        "recovery_key": recovery_key,
        "wrapped_key": wrap_epoch_key(recovery_scope, recovery_key, epoch_key),
        "expected": prepared.history,
        "encrypted_manifest": encrypted[manifest],
        "read": encrypted.get,
    }
    missing = seal(
        ArchiveBlobKind.MANIFEST,
        codec.encode(
            [
                2,
                prepared.history.metadata_digest.raw,
                metadata.raw,
                [[SPACE.raw, target.capture.sequence, target.snapshot.raw]],
                [row for row in contents if row[0] != request.snapshot.raw],
            ]
        ),
    )
    other = replace(completion, manifest=missing)
    with pytest.raises(ContentError, match="missing object"):
        recover_archive_objects(
            **(
                settings
                | {
                    "expected_completion": other,
                    "signature": signer.sign_exact(other.signing_bytes()),
                    "encrypted_manifest": encrypted[missing],
                }
            )
        )
    _, objects, recovered = recover_archive_objects(**settings)
    assert recovered == image and objects == frames
    snapshot = content.Verifier(objects.get).snapshot(request.snapshot)
    assert snapshot[(b"member",)].data == b"durable but pending"
    destination = tmp_path / "destination"
    if retain_stage:
        assert StoredObjectId(draft.stage_evidence.raw) in objects
        retained = content.Verifier(objects.get).snapshot(draft.stage_state)
        assert retained[(b"0",)].data == b"displaced native bytes"
        with pytest.raises(ContentError, match="active in-place restore"):
            install_archive_history(destination, **settings)
        assert not destination.exists()
        with pytest.raises(ContentError, match="absent from the archived restore"):
            recover_archived_restore(
                operation=RestoreOperationId(bytes(16)),
                snapshot=draft.stage_state,
                **settings,
            )
        with pytest.raises(ContentError, match="absent from the archived restore"):
            recover_archived_restore(
                operation=draft.intent.operation,
                snapshot=request.snapshot,
                **settings,
            )
        rescued = recover_archived_restore(
            operation=draft.intent.operation,
            snapshot=draft.stage_state,
            **settings,
        )
        with DetachedStore.initialize(destination, REPO) as fresh:
            before = fresh.register_workspace(SPACE)
            saved = fresh.append_capture(
                SPACE,
                rescued.state,
                dict(rescued.objects).get,
                expected=before,
                key=b"rescue",
            )
            assert (
                fresh.read_snapshot(saved.capture, max_file_bytes=128)[(b"0",)].data
                == b"displaced native bytes"
            )
    else:
        install_archive_history(destination, **settings)
        install_archive_history(destination, **settings)
        with DetachedStore.open(destination, REPO) as fresh:
            assert fresh.inspect_request(SPACE, b"pending") == request
            replay = fresh.append_capture(
                SPACE,
                request.snapshot,
                lambda _: None,
                expected=fresh.workspace(SPACE),
                key=b"pending",
            )
            assert replay.changed and replay.snapshot == request.snapshot


@pytest.mark.parametrize(
    "store_type",
    [ArchiveWorkflowStore, GovernedWorkflowStore],
    ids=["archive", "governed"],
)
def test_archive_pins_exact_completed_image_and_replays_verified_receipt(
    tmp_path, store_type
):
    signer = external_signer(tmp_path / "receipt.pem")
    scope = ArchiveScope(
        AccountId(b"a" * 32), REPO, ArchiveEpochId(b"e" * 32), ArchiveBlobKind.MANIFEST
    )
    key = b"backup"
    epoch_key = bytes(range(32))
    earlier_peer = archived_peer = None
    with attached(tmp_path / "repo", store_type=store_type) as (
        store,
        path,
        work,
        _,
    ):
        member = work / "member"
        member.write_bytes(b"earlier Save")
        first = store.save_attached(SPACE, b"first")
        store._metadata.create_draft(
            store.workspace(SPACE), first.capture, key=b"closed"
        )
        closed = store._metadata.close_draft(SPACE, b"closed")
        if isinstance(store, GovernedWorkflowStore):
            authority = authority_epoch(signer, REPO, 0, None, [[signer.public_key, 7]])
            epoch = verify_authority_bundle(
                repository=REPO, trusted_root=signer.public_key, records=(authority,)
            ).heads[0]
            genesis_state, objects = state({})
            genesis = VerifiedBasis(
                REPO, BasisKind.ACCEPTED, RecordId(b"g" * 32), genesis_state
            )
            roster = ReviewRoster(
                REPO, epoch, ((signer.public_key, PrincipalId(b"p" * 32)),)
            )
            policy = RequiredReview(None, roster, 0)
            store.set_authority(signer.public_key, (authority,))
            store.seed(genesis, freeze_snapshot(genesis_state, objects.get))
            store.set_review_policy(policy, signer.sign_exact(policy.signing_bytes()))

            def offered(record):
                frames = {}
                header = store.offer_incremental(record, signer, frames.__setitem__)
                return ArchivedPeerHistory(
                    header,
                    frames.get,
                    signer.public_key,
                    record,
                    epoch,
                    policy.identity,
                )

            earlier_peer = offered(genesis.record)
            store.reserve(
                first.capture,
                b"publish",
                topic=TopicId(b"p" * 16),
                previous=None,
                basis=genesis,
                selections=(Selection((b"member",)),),
                epoch=epoch,
                author=signer.public_key,
            )
            candidate = store.publish(SPACE, b"publish", signer)
            _, review = store.acceptance_review_context(
                (candidate.identity,), expected_parent=genesis
            )
            accepted = store.accept_intent(
                b"accept",
                AcceptanceIntent(
                    genesis,
                    candidate.identity,
                    candidate.intent.state,
                    epoch,
                    signer.public_key,
                    review_context=review,
                ),
                signer,
            )
            archived_peer = offered(accepted.record)

        def retain_pending(key):
            def cut(event):
                if event == "pending-committed":
                    raise OSError("Save interrupted after Pending")

            store._metadata.fault = cut
            with pytest.raises(StoreError, match="UncertainCommit"):
                store.save_attached(SPACE, key)
            store._metadata.fault = None

        retain_pending(b"stale")
        member.write_bytes(b"only in the finished backup")
        old = store.save_attached(SPACE, b"old")
        revised = store._metadata.create_draft(
            store.workspace(SPACE), first.capture, key=b"open"
        )
        unchanged = store.save_attached(SPACE, b"same bytes")
        retain_pending(b"eligible")

        def interrupt(event):
            if event == "archive-image-copied":
                member.write_bytes(b"later live bytes")
                with store_type.open(path, REPO) as writer:
                    assert (
                        writer.save_attached(SPACE, b"newer").capture.sequence
                        == old.capture.sequence + 1
                    )
            if event == "archive-prepare-committed":
                raise OSError("lost backup receipt")

        store._metadata._event = interrupt
        with pytest.raises(StoreError, match="UncertainCommit"):
            store.prepare_archive(key, scope, signer.public_key)

    with store_type.open(path, REPO) as reopened:
        prepared = reopened.prepare_archive(key, scope, signer.public_key)
        assert tuple(item.capture for item in prepared.history.saves) == (
            first.capture,
            old.capture,
        )
        assert reopened.workspace(SPACE).cursor != old.capture
        with pytest.raises(StoreError, match="original archive key"):
            reopened.prepare_archive(
                key, replace(scope, epoch=ArchiveEpochId(bytes(32))), signer.public_key
            )
        image = reopened.read_archive_image(key)
        with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
            db.deserialize(image)
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert db.execute("SELECT cursor FROM space").fetchone() == (
                old.capture.sequence,
            )
        encrypted = {}

        def seal(kind, raw):
            envelope = seal_archive_blob(replace(scope, kind=kind), epoch_key, raw)
            identity = CiphertextId(hashlib.sha256(envelope).digest())
            encrypted[identity] = envelope
            return identity

        meta = seal(ArchiveBlobKind.INDEX, image)
        members = {}
        for saved in (first, old):
            members.update(
                freeze_snapshot(saved.snapshot, reopened._metadata._files.read).objects
            )
        inventory = [
            [obj.raw, seal(ArchiveBlobKind.OBJECT, data).raw]
            for obj, data in sorted(members.items(), key=lambda item: item[0].raw)
        ]
        raw_manifest = seal_archive_blob(
            scope,
            epoch_key,
            codec.encode(
                [
                    1,
                    prepared.history.metadata_digest.raw,
                    meta.raw,
                    [
                        [SPACE.raw, saved.capture.sequence, saved.snapshot.raw]
                        for saved in (first, old)
                    ],
                    inventory,
                ]
            ),
        )
        manifest = CiphertextId(hashlib.sha256(raw_manifest).digest())
        completion = reopened.begin_archive_upload(key, manifest)
        signature = signer.sign_exact(completion.signing_bytes())
        with pytest.raises(ContentError, match="missing exact archive ciphertext"):
            reopened.complete_archive(
                key,
                signature=signature,
                epoch_key=epoch_key,
                encrypted_manifest=raw_manifest,
                read=lambda _: None,
            )

        def lose_ack(event):
            if event == "archive-complete-committed":
                raise OSError("lost completion response")

        reopened._metadata._event = lose_ack
        with pytest.raises(StoreError, match="UncertainCommit"):
            reopened.complete_archive(
                key,
                signature=signature,
                epoch_key=epoch_key,
                encrypted_manifest=raw_manifest,
                read=encrypted.get,
            )

    with store_type.open(path, REPO) as reopened:
        replay = reopened.complete_archive(
            key,
            signature=signature,
            epoch_key=epoch_key,
            encrypted_manifest=raw_manifest,
            read=lambda _: pytest.fail("historical receipt reread bytes"),
        )
        assert replay.history == prepared.history and replay.manifest == manifest
        with reopened._metadata._connection(read_only=False) as db:
            assert db.execute(
                "SELECT space,seq,snapshot FROM archive_save_pin"
            ).fetchall() == [
                (SPACE.raw, saved.capture.sequence, saved.snapshot.raw)
                for saved in (first, old)
            ]
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []

    recovery_key = os.urandom(32)
    wrapped = wrap_epoch_key(
        replace(scope, kind=ArchiveBlobKind.RECOVERY_KEY), recovery_key, epoch_key
    )
    destination = tmp_path / "recovered"
    inputs = {
        "expected_completion": completion,
        "trusted_receipt_key": signer.public_key,
        "signature": signature,
        "recovery_key": recovery_key,
        "wrapped_key": wrapped,
        "expected": prepared.history,
        "encrypted_manifest": raw_manifest,
        "read": encrypted.get,
    }
    with pytest.raises(ContentError, match="missing exact archive ciphertext"):
        install_archive_history(destination, **(inputs | {"read": lambda _: None}))
    with pytest.raises(ContentError, match="archive authentication failed"):
        install_archive_history(destination, **(inputs | {"recovery_key": bytes(32)}))
    assert not destination.exists()
    install_archive_history(destination, **inputs)
    install_archive_history(destination, **inputs)
    with DetachedStore.open(destination, REPO, read_only=True) as fresh:
        assert fresh.workspace(SPACE).cursor == old.capture
        assert [entry.identity for entry in fresh.history(SPACE)] == [
            first.capture,
            old.capture,
        ]
        old_tree = fresh.read_snapshot(old.capture, max_file_bytes=128)
        assert old_tree[(b"member",)].data == b"only in the finished backup"
        assert fresh.inspect_request(SPACE, b"old").result == old
        assert fresh.inspect_request(SPACE, b"same bytes").result == unchanged
        assert fresh.inspect_draft(SPACE, b"closed") == replace(closed, stale=True)
        assert fresh.inspect_draft(SPACE, b"open") == revised
        stale = fresh.inspect_request(SPACE, b"stale")
        pending = fresh.inspect_request(SPACE, b"eligible")
        assert stale.state == pending.state == "pending"
        assert stale.snapshot == first.snapshot and not stale.eligible
        assert pending.snapshot == old.snapshot and pending.eligible
        assert stale.closure == pending.closure == "verified"
    with DetachedStore.open(destination, REPO) as fresh:
        resumed = fresh.append_capture(
            SPACE,
            old.snapshot,
            lambda _: None,
            expected=fresh.workspace(SPACE),
            key=b"eligible",
        )
        assert resumed == unchanged
    if archived_peer is not None:
        combined = tmp_path / "recovered-governed"
        with pytest.raises(ContentError, match="different history or authority"):
            install_archive_history(combined, **inputs, peer=earlier_peer)
        assert not combined.exists()
        install_archive_history(combined, **inputs, peer=archived_peer)
        install_archive_history(
            combined,
            **inputs,
            peer=replace(
                archived_peer,
                fetch=lambda _: pytest.fail("existing peer fetched objects"),
            ),
        )
        with GovernedWorkflowStore.open(combined, REPO) as fresh:
            assert fresh.accepted() == accepted
            assert fresh.workspace(SPACE).cursor == old.capture
            assert fresh._metadata.inspect_request(SPACE, b"eligible").eligible
            assert fresh._metadata.inspect_draft(SPACE, b"closed") == replace(
                closed, stale=True
            )
            assert fresh._metadata.inspect_draft(SPACE, b"open") == revised
            assert fresh._metadata.history(SPACE)[-1].snapshot == old.snapshot
            with fresh._metadata._connection() as db:
                assert fresh._metadata._claim_evidence(db, SPACE) is None
        absent = (
            combined / "objects" / archived_peer.header.checkpoint.genesis.state.hex()
        )
        absent.unlink()
        with pytest.raises(ContentError, match="missing object"):
            install_archive_history(combined, **inputs, peer=archived_peer)
        assert not absent.exists()
