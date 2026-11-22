import os
from dataclasses import replace

import pytest
import test_restore_prepared_store as prepared
from yeokcham import codec
from yeokcham.object_files import StoreError
from yeokcham.restore_apply_control import PairClass, RestoreConfirmation
from yeokcham.restore_applying_store import RestoreApplyingReader, RestoreApplyingStore
from yeokcham.restore_operation_progress import OperationPhase
from yeokcham.restore_retention_store import RetainedRole

REPO, SPACE = prepared.REPO, prepared.SPACE
KEY, CHECKPOINT = prepared.KEY, prepared.CHECKPOINT


@pytest.fixture
def operation(tmp_path):
    for store, path, work, original, expected, _, _ in prepared.make_operation(
        tmp_path, RestoreApplyingStore
    ):
        staged = prepared.stage(store)
        ready = prepared.prepare(store, staged)
        confirm = RestoreConfirmation(original.identity, staged.identity, staged.nonce)
        yield store, path, work, original, expected, ready, confirm


def begin(store, confirm):
    return store.begin_applying(SPACE, key=KEY, confirmation=confirm, expected_serial=1)


def step(store, serial):
    return store.apply_next(SPACE, key=KEY, expected_serial=serial)


def test_confirmation_and_all_three_move_kinds_preserve_originals(operation):
    store, path, work, original, expected, ready, confirm = operation
    stage = prepared.generation(path, original)
    keys = {
        name: (work / name).lstat().st_ino
        for name in (
            "convert",
            "convert/original-link",
            "f",
            "remove",
            "remove/only-copy",
        )
    }
    staged_file = (stage / "2").lstat().st_ino
    with pytest.raises(StoreError, match="RecoveryRequired"):
        step(store, 1)
    with pytest.raises(StoreError, match="RequestMismatch"):
        begin(store, replace(confirm, nonce=b"x" * 16))
    current = begin(store, confirm)
    assert current.progress.phase is OperationPhase.APPLYING
    assert current.progress.serial == 2
    assert (work / "f").lstat().st_ino == keys["f"]
    assert (work / "f").read_bytes() == b"unsaved"
    with RestoreApplyingReader.open(path, REPO) as reader:
        assert reader.inspect_application(SPACE, KEY).classification is PairClass.PRE
        assert reader.inspect_prepared(SPACE, KEY) == ready

    results = []
    for ordinal in range(5):
        result = step(store, 2 + ordinal)
        assert result.operation.progress.serial == 3 + ordinal
        assert result.pair.ordinal == ordinal
        assert codec.decode(result.pair.wire)[11] == 3
        results.append(result)
    assert step(store, 2) == results[0]
    assert begin(store, confirm) == current
    assert step(store, 7).pair is None
    assert (work / "f").lstat().st_ino == staged_file
    assert (work / "f").read_bytes() == b"target executable"
    assert (work / "convert").read_bytes() == b"directory becomes file"
    assert (work / "empty").is_dir()
    assert os.readlink(work / "new" / "link") == "../f"
    assert not (work / "remove").exists()
    for slot, name in (
        ("0", "convert"),
        ("0/original-link", "convert/original-link"),
        ("2", "f"),
        ("4", "remove"),
        ("4/only-copy", "remove/only-copy"),
    ):
        assert (stage / slot).lstat().st_ino == keys[name]
    assert (stage / "2").read_bytes() == b"unsaved"
    assert (stage / "4" / "only-copy").read_bytes() == b"precious"
    assert os.readlink(stage / "0" / "original-link") == "../f"
    assert store.workspace(SPACE).cursor == expected.cursor
    assert store.workspace(SPACE).version == expected.version
    with RestoreApplyingReader.open(path, REPO) as reader:
        replay = reader.inspect_application(SPACE, KEY)
        assert (replay.acknowledged, replay.total, replay.classification) == (
            5,
            5,
            None,
        )
        assert reader.inspect_pair(SPACE, KEY, 2) == results[2].pair
        tree = reader.read_retained_state(
            SPACE,
            KEY,
            CHECKPOINT,
            RetainedRole.WORKING,
            max_file_bytes=100,
        )
        assert tree[b"f",].data == b"unsaved"


def test_foreign_live_destination_pauses_without_overwriting_and_resumes(operation):
    store, path, work, original, _, _, confirm = operation
    begin(store, confirm)
    step(store, 2)
    stage = prepared.generation(path, original)
    foreign = work / "empty"
    foreign.write_bytes(b"foreign work")
    suspended = step(store, 3)
    assert suspended.operation.progress.phase is OperationPhase.PAUSED
    assert suspended.operation.progress.reason == "pair-unverified"
    assert suspended.pair is None
    assert step(store, 3) == suspended
    assert foreign.read_bytes() == b"foreign work"
    assert (stage / "1").is_dir()
    with pytest.raises(StoreError, match="RecoveryRequired"):
        store.resume_applying(SPACE, key=KEY, expected_serial=4)
    foreign.rename(work / "kept-foreign")
    resumed = store.resume_applying(SPACE, key=KEY, expected_serial=4)
    assert resumed.progress.phase is OperationPhase.APPLYING
    assert resumed.progress.serial == 5
    assert step(store, 5).pair.ordinal == 1
    assert (work / "kept-foreign").read_bytes() == b"foreign work"
