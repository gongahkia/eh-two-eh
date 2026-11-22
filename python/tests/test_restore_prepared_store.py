import os
import sqlite3
from contextlib import closing

import pytest
import test_restore_plan_store as plans
from yeokcham import codec, observation
from yeokcham.attachment_control import AttachmentToken
from yeokcham.errors import Code, ContentError
from yeokcham.object_files import StoreError
from yeokcham.restore_operation_progress import OperationPhase
from yeokcham.restore_prepared_store import RestorePreparedReader, RestorePreparedStore

REPO, SPACE = plans.REPO, plans.SPACE
KEY, CHECKPOINT = b"original restore", b"working safety"


def save_directory(store, path, key):
    with observation.observe_directory(os.fsencode(path)) as observed:
        assert isinstance(observed, observation.ObservedDirectory)
        return store.append_capture(
            SPACE,
            observed.snapshot,
            observed.resolve,
            expected=store.workspace(SPACE),
            key=key,
        )


@pytest.fixture
def operation(tmp_path):
    path, live, staging, desired = (
        tmp_path / name for name in ("store", "work", "provision", "target")
    )
    for directory in (live, staging, desired):
        directory.mkdir(mode=0o700)
    (desired / "f").write_bytes(b"target executable")
    (desired / "f").chmod(0o700)
    (desired / "new").mkdir()
    (desired / "new" / "link").symlink_to("../f")
    (desired / "empty").mkdir()
    (desired / "convert").write_bytes(b"directory becomes file")
    with RestorePreparedStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        attachment = store.attach(
            SPACE,
            parent=live,
            staging=staging,
            leaf=b"report",
            key=b"attach",
            token=AttachmentToken(b"t" * 16),
        )
        target = save_directory(store, desired, b"earlier")
        baseline = plans.save(store, b"saved baseline", b"current")
        expected = store.workspace(SPACE)
        store.record_plan(
            expected=expected,
            attachment=attachment,
            target=target.capture,
            target_state=target.snapshot,
            key=KEY,
        )
        operation = store.start_operation(SPACE, key=KEY)
        work = live / "report"
        (work / "f").write_bytes(b"unsaved")
        (work / "remove").mkdir()
        (work / "remove" / "only-copy").write_bytes(b"precious")
        (work / "convert").mkdir()
        (work / "convert" / "original-link").symlink_to("../f")
        retained = store.retain_state(
            SPACE,
            key=KEY,
            capture_key=CHECKPOINT,
            expected_serial=0,
        )
        yield store, path, work, operation, expected, retained, baseline


def stage(store, *, serial=0, capture=CHECKPOINT):
    return store.stage_restore(
        SPACE, key=KEY, capture_key=capture, expected_serial=serial
    )


def prepare(store, staged, serial=0):
    return store.prepare_restore(
        SPACE, key=KEY, plan=staged.identity, expected_serial=serial
    )


def generation(path, operation):
    return path / "staging" / "restore" / operation.identity.hex() / "0"


def test_stages_exact_target_and_reserves_slots_without_moving_originals(operation):
    store, path, work, original, expected, retained, baseline = operation
    f_inode = (work / "f").stat().st_ino
    original_link = (work / "convert" / "original-link").lstat().st_ino
    staged = stage(store)
    actions = [codec.decode(raw) for raw in staged.actions]
    assert [value[5] for value in actions] == [
        [b"convert"],
        [b"empty"],
        [b"f"],
        [b"new"],
        [b"remove"],
    ]
    assert [value[11] for value in actions] == [1, 0, 1, 0, 2]
    plan = codec.decode(staged.plan)
    assert plan[12:15] == [
        baseline.snapshot.raw,
        retained.working.raw,
        retained.working.raw,
    ]
    assert [b"convert", b"original-link"] in plan[17]
    assert [b"remove", b"only-copy"] in plan[17]
    slots = generation(path, original)
    assert {p.name for p in slots.iterdir()} == {"0", "1", "2", "3"}
    assert (slots / "2").read_bytes() == b"target executable"
    assert (slots / "2").stat().st_mode & 0o111
    assert os.readlink(slots / "3" / "link") == "../f"
    assert (slots / "1").is_dir()
    assert actions[2][9] == actions[2][10] == [staged.stage.value(), b"2"]
    assert actions[4][9] is None and actions[4][10] == [staged.stage.value(), b"4"]
    assert store.workspace(SPACE) == expected

    prepared = prepare(store, staged)
    assert prepared.operation.progress.phase is OperationPhase.PREPARED
    assert prepared.operation.progress.serial == 1
    assert prepared.reserved_sequence == expected.next_sequence
    assert store.workspace(SPACE).cursor == expected.cursor
    assert store.workspace(SPACE).version == expected.version
    assert store.workspace(SPACE).next_sequence == expected.next_sequence + 1
    assert (work / "f").stat().st_ino == f_inode
    assert (work / "f").read_bytes() == b"unsaved"
    assert (work / "convert" / "original-link").lstat().st_ino == original_link
    assert (work / "remove" / "only-copy").read_bytes() == b"precious"
    assert not (slots / "4").exists()
    with RestorePreparedReader.open(path, REPO) as reader:
        assert reader.inspect_staged(SPACE, KEY) == staged
        assert reader.inspect_prepared(SPACE, KEY) == prepared
        assert reader.verify_prepared(SPACE, KEY) == prepared
        assert reader.inspect_recovery(SPACE, KEY).blocker is None
    assert prepare(store, staged) == prepared
    with pytest.raises(StoreError, match="Busy"):
        plans.save(store, b"other Save", b"blocked Save")
    with closing(plans.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        for table in ("restore_staged", "restore_prepared"):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(f"DELETE FROM {table}")


def test_same_bytes_substitution_or_occupied_retained_slot_refuses_prepared(operation):
    store, path, work, original, expected, _, _ = operation
    staged = stage(store)
    first = work / "f"
    first.rename(work / "preserved")
    first.write_bytes(b"unsaved")
    # The working State alone is insufficient for an original identity proof.
    (work / "preserved").rename(path.parent / "saved-original")
    with pytest.raises(ContentError) as refusal:
        prepare(store, staged)
    assert refusal.value.code is Code.INTEGRITY
    assert first.read_bytes() == (path.parent / "saved-original").read_bytes()
    assert store.workspace(SPACE) == expected
    assert generation(path, original).is_dir()
    with RestorePreparedReader.open(path, REPO) as reader:
        assert reader.inspect_prepared(SPACE, KEY) is None


def test_foreign_private_slot_refuses_prepared_and_preserves_both_sides(operation):
    store, path, work, original, expected, _, _ = operation
    staged = stage(store)
    slot = generation(path, original) / "4"
    slot.write_bytes(b"foreign but keep")
    with pytest.raises(ContentError) as refusal:
        prepare(store, staged)
    assert refusal.value.code is Code.INTEGRITY
    assert store.workspace(SPACE) == expected
    assert slot.read_bytes() == b"foreign but keep"
    assert (work / "remove" / "only-copy").read_bytes() == b"precious"
