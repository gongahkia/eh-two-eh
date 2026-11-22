"""Qualification of final retention, original-key replay and Space release."""

from contextlib import closing

import pytest
import test_restore_committed_store as committed
import test_restore_materialized_store as materialized
import test_restore_prepared_store as prepared
from yeokcham.attachment_control import AttachmentClaimId, AttachmentSealId
from yeokcham.attachment_writer import AttachmentReceipt
from yeokcham.object_files import StoreError
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_completed_store import (
    RestoreCompletedReader,
    RestoreCompletedStore,
)
from yeokcham.restore_operation_progress import (
    OperationAction,
    OperationPhase,
    PauseReason,
)

REPO, SPACE, KEY, CHECKPOINT = (
    prepared.REPO,
    prepared.SPACE,
    prepared.KEY,
    prepared.CHECKPOINT,
)
probe = prepared.probe


@pytest.fixture
def operation(tmp_path):
    for store, path, work, original, _, _, _ in prepared.make_operation(
        tmp_path, RestoreCompletedStore
    ):
        staged = prepared.stage(store)
        prepared.prepare(store, staged)
        store.begin_applying(
            SPACE,
            key=KEY,
            expected_serial=1,
            confirmation=RestoreConfirmation(
                original.identity, staged.identity, staged.nonce
            ),
        )
        materialized.apply_all(store)
        proof = materialized.materialize(store)
        switched = committed.commit(store)
        yield store, path, work, original, staged, proof, switched


def complete(store, serial=9):
    return store.complete_restore(SPACE, key=KEY, expected_serial=serial)


def test_done_retains_originals_and_releases_the_space_for_save_and_restore(operation):
    store, path, work, original, staged, proof, switched = operation
    state = store.workspace(SPACE)
    slots = prepared.generation(path, original)
    kept = [slots / "2", slots / "0" / "original-link", slots / "4" / "only-copy"]
    inodes = [entry.lstat().st_ino for entry in kept]
    (work / "later").write_bytes(b"later private edit")
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"ordinary", b"next Save")
    with RestoreCompletedReader.open(path, REPO) as reader:
        assert reader.inspect_completed(SPACE, KEY) is None
    with pytest.raises(StoreError, match="Stale"):
        complete(store, 8)

    done = complete(store)
    assert done.operation.progress.phase is OperationPhase.COMPLETED
    assert done.operation.progress.serial == 10
    assert done.receipt.label == "Done"
    assert done.receipt.switched == switched.receipt
    assert done.receipt.generation == staged.stage
    assert done.receipt.retained_state == proof.proof.retained_state
    assert store.workspace(SPACE) == state
    assert (work / "later").read_bytes() == b"later private edit"
    assert [entry.lstat().st_ino for entry in kept] == inodes
    assert [
        kept[0].read_bytes(),
        kept[1].readlink().as_posix(),
        kept[2].read_bytes(),
    ] == [b"unsaved", "../f", b"precious"]
    assert (
        store.retain_state(
            SPACE, key=KEY, capture_key=CHECKPOINT, expected_serial=0
        ).operation
        == original.identity
    )
    with pytest.raises(StoreError, match="retention is closed"):
        store.retain_state(
            SPACE, key=KEY, capture_key=b"after Done", expected_serial=10
        )

    saved = prepared.plans.save(store, b"ordinary", b"next Save")
    with RestoreCompletedReader.open(path, REPO) as reader:
        assert reader.history(SPACE)[-1].parent == switched.receipt.target.identity
        assert reader.inspect_completed(SPACE, KEY) == done
        assert reader.inspect_committed(SPACE, KEY) == switched
        assert reader.inspect_materialized(SPACE, KEY) == proof
        assert reader.inspect_pair(SPACE, KEY, 2) is not None
        assert reader.inspect_recovery(SPACE, KEY).operation == done.operation
        pins = {(role, root) for role, root in _completed_pins(path, original)}
        assert ("retained", done.receipt.retained_state.raw) in pins
        assert ("target", proof.proof.state.raw) in pins
        assert ("working", switched.receipt.safety.snapshot.raw) in pins
        assert {role for role, _ in pins} == {
            "baseline",
            "target",
            "working",
            "retained",
            "pair-state",
            "pair-observation",
            "materialized-observation",
        }

    intent = original.plan.intent
    next_key = b"second restore"
    target = switched.receipt.target
    store.record_plan(
        expected=store.workspace(SPACE),
        attachment=AttachmentReceipt(
            AttachmentClaimId(intent.attachment_claim),
            AttachmentSealId(intent.attachment_seal),
        ),
        target=target.identity,
        target_state=target.snapshot,
        key=next_key,
    )
    second = store.start_operation(SPACE, key=next_key)
    store.retain_state(SPACE, key=next_key, capture_key=CHECKPOINT, expected_serial=0)
    next_stage = store.stage_restore(
        SPACE, key=next_key, capture_key=CHECKPOINT, expected_serial=0
    )
    next_prepared = store.prepare_restore(
        SPACE, key=next_key, plan=next_stage.identity, expected_serial=0
    )
    assert next_prepared.reserved_sequence == saved.capture.sequence + 1
    assert complete(store) == done
    assert committed.commit(store) == switched
    store.begin_applying(
        SPACE,
        key=next_key,
        expected_serial=1,
        confirmation=RestoreConfirmation(
            second.identity, next_stage.identity, next_stage.nonce
        ),
    )
    for serial in range(2, 2 + len(next_stage.actions)):
        store.apply_next(SPACE, key=next_key, expected_serial=serial)
    materialized_serial = 2 + len(next_stage.actions)
    store.materialize_restore(SPACE, key=next_key, expected_serial=materialized_serial)
    second_switch = store.commit_restore(
        SPACE, key=next_key, expected_serial=materialized_serial + 1
    )
    assert (
        store.complete_restore(
            SPACE, key=next_key, expected_serial=second_switch.operation.progress.serial
        ).receipt.label
        == "Done"
    )
    assert [entry.lstat().st_ino for entry in kept] == inodes
    assert complete(store) == done


def _completed_pins(path, operation):
    with closing(prepared.plans.connect(path)) as db:
        return db.execute(
            "SELECT role,root FROM restore_completed_pin WHERE operation=?",
            (operation.identity.raw,),
        ).fetchall()


def test_done_qualifies_the_private_stage_even_after_the_live_root_moves(operation):
    store, _, work, _, _, _, switched = operation
    moved = work.with_name("moved")
    work.rename(moved)
    work.mkdir()
    (work / "new occupant").write_bytes(b"foreign data")
    assert complete(store).receipt.switched == switched.receipt
    assert (work / "new occupant").read_bytes() == b"foreign data"
    assert (moved / "f").read_bytes() == b"target executable"


def test_unverified_original_keeps_the_space_owned_until_original_key_retry(operation):
    store, path, work, original, _, _, switched = operation
    slots = prepared.generation(path, original)
    link = slots / "0" / "original-link"
    displaced_name = work.parent / "original-link"
    link.rename(displaced_name)
    link.symlink_to("../f")
    foreign_inode = link.lstat().st_ino
    paused = complete(store)
    assert paused.receipt is None
    assert paused.operation.progress.action is OperationAction.COMPLETE_PAUSE
    assert paused.operation.progress.reason is PauseReason.RETENTION_UNVERIFIED
    assert complete(store) == paused
    assert committed.commit(store) == switched
    with RestoreCompletedReader.open(path, REPO) as reader:
        assert reader.inspect_completed(SPACE, KEY) is None
        assert (
            reader.inspect_recovery(SPACE, KEY).blocker
            is PauseReason.RETENTION_UNVERIFIED
        )
    assert _completed_pins(path, original) == []
    with pytest.raises(StoreError, match="Busy"):
        prepared.plans.save(store, b"ordinary", b"blocked")
    with pytest.raises(StoreError, match="retained original differs"):
        store.resume_completion(SPACE, key=KEY, expected_serial=10)
    assert link.lstat().st_ino == foreign_inode
    assert displaced_name.is_symlink()

    link.rename(work.parent / "foreign-link")
    displaced_name.rename(link)
    resumed = store.resume_completion(SPACE, key=KEY, expected_serial=10)
    assert resumed.progress.phase is OperationPhase.COMMITTED
    done = complete(store, 11)
    assert done.receipt.switched == switched.receipt
    assert store.resume_completion(SPACE, key=KEY, expected_serial=10) == resumed
    assert complete(store) == paused
    assert complete(store, 11) == done
    assert (work.parent / "foreign-link").lstat().st_ino == foreign_inode
