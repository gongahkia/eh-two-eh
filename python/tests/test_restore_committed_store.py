import pytest
import test_restore_materialized_store as materialized
import test_restore_prepared_store as prepared
from yeokcham.attachment_control import AttachmentToken
from yeokcham.object_files import StoreError
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_committed_store import (
    RestoreCommittedReader,
    RestoreCommittedStore,
)
from yeokcham.restore_operation_progress import OperationPhase

REPO, SPACE, KEY, CHECKPOINT = (
    prepared.REPO,
    prepared.SPACE,
    prepared.KEY,
    prepared.CHECKPOINT,
)
probe = prepared.probe


@pytest.fixture
def operation(tmp_path):
    for (
        store,
        path,
        work,
        original,
        expected,
        retained,
        baseline,
    ) in prepared.make_operation(
        tmp_path,
        RestoreCommittedStore,
    ):
        ordinary = prepared.plans.save(store, b"saved baseline", KEY)
        assert ordinary.capture == baseline.capture and not ordinary.changed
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
        yield store, path, work, original, expected, retained, proof


def commit(store, serial=8):
    return store.commit_restore(SPACE, key=KEY, expected_serial=serial)


def test_publishes_reserved_safety_save_and_selects_exact_target(operation):
    store, path, work, original, expected, retained, ready = operation
    allocated = store.workspace(SPACE).next_sequence
    stage = prepared.generation(path, original)
    kept_inode = (stage / "2").stat().st_ino
    (work / "f").write_bytes(b"later private edit")

    switched = commit(store)
    assert switched.operation.progress.phase is OperationPhase.COMMITTED
    assert switched.operation.progress.serial == 9
    receipt = switched.receipt
    assert receipt.label == "Switched"
    assert receipt.target.identity == original.plan.intent.target
    assert receipt.target.snapshot == retained.target
    assert receipt.safety.identity.sequence == expected.next_sequence
    assert receipt.safety.parent == expected.cursor
    assert receipt.safety.snapshot == retained.working
    assert receipt.version == expected.version + 1
    state = store.workspace(SPACE)
    assert state.cursor == receipt.target.identity and state.version == receipt.version
    assert state.next_sequence == allocated

    with RestoreCommittedReader.open(path, REPO) as reader:
        assert reader.inspect_committed(SPACE, KEY) == switched
        assert reader.inspect_materialized(SPACE, KEY) == ready
        assert reader.inspect_operation(SPACE, KEY) == switched.operation
        history = reader.history(SPACE)
        assert len(history) == 3
        assert history[0] == receipt.target and history[-1] == receipt.safety
        safety = reader.read_snapshot(receipt.safety.identity, max_file_bytes=100)
        assert safety[b"f",].data == b"unsaved"
        assert safety[b"remove", b"only-copy"].data == b"precious"
        ordinary = reader.inspect_request(SPACE, KEY)
        assert ordinary.result.capture == expected.cursor
    assert materialized.materialize(store) == ready
    assert commit(store) == switched
    with pytest.raises(StoreError, match="Stale"):
        commit(store, 9)
    assert (work / "f").read_bytes() == b"later private edit"
    assert (stage / "2").stat().st_ino == kept_inode
    assert (stage / "2").read_bytes() == b"unsaved"


def test_selects_an_existing_equal_state_save_without_a_new_safety_save(tmp_path):
    path, live, stage = (tmp_path / name for name in ("store", "live", "provision"))
    live.mkdir(mode=0o700)
    stage.mkdir(mode=0o700)
    with RestoreCommittedStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        attachment = store.attach(
            SPACE,
            parent=live,
            staging=stage,
            leaf=b"report",
            key=b"attach",
            token=AttachmentToken(b"t" * 16),
        )
        target = prepared.plans.save(store, b"same bytes", b"earliest")
        prepared.plans.save(store, b"different bytes", b"middle")
        source = prepared.plans.save(store, b"same bytes", b"latest")
        assert source.snapshot == target.snapshot and source.capture != target.capture
        (live / "report" / "f").write_bytes(b"same bytes")
        preimage = store.workspace(SPACE)
        store.record_plan(
            expected=preimage,
            attachment=attachment,
            target=target.capture,
            target_state=target.snapshot,
            key=KEY,
        )
        op = store.start_operation(SPACE, key=KEY)
        store.retain_state(SPACE, key=KEY, capture_key=CHECKPOINT, expected_serial=0)
        staged = prepared.stage(store)
        assert staged.actions == ()
        assert prepared.prepare(store, staged).reserved_sequence is None
        store.begin_applying(
            SPACE,
            key=KEY,
            expected_serial=1,
            confirmation=RestoreConfirmation(
                op.identity, staged.identity, staged.nonce
            ),
        )
        with pytest.raises(StoreError, match="Materialized"):
            commit(store, 2)
        materialized.materialize(store, 2)
        receipt = commit(store, 3).receipt
        assert receipt.target.identity == target.capture
        assert receipt.safety is None
        assert store.workspace(SPACE).cursor == target.capture
        assert store.workspace(SPACE).next_sequence == preimage.next_sequence
        assert store.workspace(SPACE).version == preimage.version + 1
    with RestoreCommittedReader.open(path, REPO) as reader:
        assert len(reader.history(SPACE)) == 3
        assert reader.inspect_committed(SPACE, KEY).receipt == receipt
