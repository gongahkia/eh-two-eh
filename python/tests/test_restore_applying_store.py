import errno
import importlib
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace

import pytest
import test_restore_prepared_store as prepared
from yeokcham import codec
from yeokcham.object_files import StoreError
from yeokcham.restore_apply_control import PairClass, RestoreConfirmation
from yeokcham.restore_apply_native import NativeApplication
from yeokcham.restore_applying_store import RestoreApplyingReader, RestoreApplyingStore
from yeokcham.restore_operation_progress import OperationPhase
from yeokcham.restore_retention_store import RetainedRole

REPO, SPACE = prepared.REPO, prepared.SPACE
KEY, CHECKPOINT = prepared.KEY, prepared.CHECKPOINT
probe = prepared.probe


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


def test_late_install_collision_never_overwrites_the_foreign_name(
    operation, monkeypatch
):
    store, path, work, original, _, _, confirm = operation
    begin(store, confirm)
    step(store, 2)
    stage = prepared.generation(path, original)
    staged_inode = (stage / "1").stat().st_ino
    foreign = work / "empty"

    def race(event):
        if event == "restore-action-before-rename":
            foreign.write_bytes(b"appeared after verification")

    monkeypatch.setattr(store._metadata, "_event", race)
    result = step(store, 3)
    assert result.operation.progress.phase is OperationPhase.PAUSED
    assert result.pair is None
    assert foreign.read_bytes() == b"appeared after verification"
    assert (stage / "1").stat().st_ino == staged_inode
    with RestoreApplyingReader.open(path, REPO) as reader:
        assert reader.inspect_pair(SPACE, KEY, 1) is None


def test_modified_retained_inode_cannot_be_acknowledged(operation, monkeypatch):
    store, path, work, original, _, _, confirm = operation
    begin(store, confirm)
    step(store, 2)
    step(store, 3)
    stage = prepared.generation(path, original)
    inode = (work / "f").stat().st_ino
    # an outside writer can keep a descriptor open across exchange
    with (work / "f").open("r+b", buffering=0) as retained:

        def race(event):
            if event == "restore-action-renamed":
                retained.write(b"changed")

        monkeypatch.setattr(store._metadata, "_event", race)
        result = step(store, 4)
    assert result.operation.progress.phase is OperationPhase.PAUSED
    assert result.pair is None
    assert (stage / "2").stat().st_ino == inode
    assert (stage / "2").read_bytes() == b"changed"
    assert (work / "f").read_bytes() == b"target executable"
    with pytest.raises(StoreError, match="RecoveryRequired"):
        store.resume_applying(SPACE, key=KEY, expected_serial=5)


@pytest.mark.parametrize("location", ["ancestor", "moving-directory"])
def test_late_ignore_rule_pauses_before_moving_directory(
    operation, monkeypatch, location
):
    store, path, work, original, _, _, confirm = operation
    begin(store, confirm)
    live = work / "convert"
    slot = prepared.generation(path, original) / "0"
    live_inode, stage_inode = live.stat().st_ino, slot.stat().st_ino
    if location == "ancestor":
        rules, data = work / ".yeokchamignore", b"convert/\n"
    else:
        rules, data = live / ".yeokchamignore", b"original-link\n"

    def activate(event):
        if event == "restore-action-before-rename":
            rules.write_bytes(data)

    monkeypatch.setattr(store._metadata, "_event", activate)
    blocked = step(store, 2)
    assert blocked.operation.progress.phase is OperationPhase.PAUSED
    assert blocked.pair is None
    assert live.stat().st_ino == live_inode
    assert os.readlink(live / "original-link") == "../f"
    assert slot.stat().st_ino == stage_inode
    assert slot.read_bytes() == b"directory becomes file"
    assert rules.read_bytes() == data


def test_late_exchange_substitution_keeps_the_original_and_foreign_entry(
    operation, monkeypatch
):
    store, path, work, original, _, _, confirm = operation
    begin(store, confirm)
    stage = prepared.generation(path, original)
    original_inode = (work / "convert").stat().st_ino
    foreign = []

    def race(event):
        if event == "restore-action-before-rename":
            (work / "convert").rename(work / "kept-original")
            (work / "convert").write_bytes(b"foreign entry at the last moment")
            foreign.append((work / "convert").stat().st_ino)

    monkeypatch.setattr(store._metadata, "_event", race)
    paused = step(store, 2)
    assert paused.operation.progress.phase is OperationPhase.PAUSED
    assert paused.pair is None
    assert (work / "kept-original").stat().st_ino == original_inode
    assert os.readlink(work / "kept-original" / "original-link") == "../f"
    assert (stage / "0").stat().st_ino == foreign[0]
    assert (stage / "0").read_bytes() == b"foreign entry at the last moment"
    assert (work / "convert").read_bytes() == b"directory becomes file"


def test_failed_parent_sync_pauses_then_confirms_the_existing_exchange(
    operation, monkeypatch
):
    store, path, work, original, _, _, confirm = operation
    begin(store, confirm)
    stage = prepared.generation(path, original)
    old = (work / "convert").stat().st_ino
    normal = os.fsync
    moved = False

    def event(name):
        nonlocal moved
        if name == "restore-action-renamed":
            moved = True

    def fail_after_rename(fd):
        nonlocal moved
        if moved:
            moved = False
            raise OSError(errno.EIO, "fixture fsync failure")
        return normal(fd)

    with monkeypatch.context() as patch:
        patch.setattr(store._metadata, "_event", event)
        patch.setattr(os, "fsync", fail_after_rename)
        paused = step(store, 2)
    assert paused.operation.progress.reason == "durability-unverified"
    assert paused.pair is None
    assert (stage / "0").stat().st_ino == old
    assert (work / "convert").read_bytes() == b"directory becomes file"
    with RestoreApplyingReader.open(path, REPO) as reader:
        status = reader.inspect_application(SPACE, KEY)
        assert status.classification is PairClass.POST
        assert status.acknowledged == 0
    store.resume_applying(SPACE, key=KEY, expected_serial=3)
    monkeypatch.setattr(NativeApplication, "_rename", _must_not_move)
    assert step(store, 4).pair.ordinal == 0
    assert (stage / "0").stat().st_ino == old


def _must_not_move(*_args):
    raise AssertionError("physical post-pair was already installed")


@pytest.mark.parametrize(
    ("cut", "ordinal"),
    [
        ("restore-action-before-rename", 0),
        ("restore-action-renamed", 0),
        ("restore-action-renamed", 1),
        ("restore-action-renamed", 4),
        ("restore-action-live-synced", 0),
        ("restore-action-stage-synced", 0),
        ("journal-sync", 0),
        ("restore-action-committed", 0),
    ],
)
def test_process_death_never_repeats_an_installed_action(
    operation, tmp_path, probe, cut, ordinal, monkeypatch
):
    store, path, work, original, expected, _, confirm = operation
    begin(store, confirm)
    for prior in range(ordinal):
        assert step(store, 2 + prior).pair.ordinal == prior
    generation = prepared.generation(path, original)
    name = ("convert", "empty", "f", "new", "remove")[ordinal]
    live, slot = work / name, generation / str(ordinal)
    live_before = live.lstat().st_ino if live.exists() else None
    stage_before = slot.lstat().st_ino if slot.exists() else None
    worker = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_applying_store import RestoreApplyingStore
with RestoreApplyingStore.open(Path(sys.argv[1]), RepositoryId(b'r'*32)) as store:
    def die(event):
        if event == sys.argv[2]:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    store.apply_next(WorkspaceId(b'w'*16), key=b'original restore',
                     expected_serial=int(sys.argv[3]))
"""
    env = os.environ.copy()
    if cut == "journal-sync":
        shim = tmp_path / "commit.so"
        importlib.import_module("persistent_attachment_boundaries").compile_faults(shim)
        env.update(
            LD_PRELOAD=str(shim),
            M1B1_FAULT_FILE=str(path / "metadata.sqlite3-journal"),
            M1B1_FAULT_MODE="kill-sync",
        )
    serial = 2 + ordinal
    killed = subprocess.run(
        [sys.executable, "-B", "-c", worker, str(path), cut, str(serial)],
        capture_output=True,
        check=False,
        env=env,
        timeout=30,
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr
    moved = cut != "restore-action-before-rename"
    if moved:
        assert (live.lstat().st_ino if live.exists() else None) == stage_before
        assert (slot.lstat().st_ino if slot.exists() else None) == live_before
        monkeypatch.setattr(NativeApplication, "_rename", _must_not_move)
    else:
        assert live.lstat().st_ino == live_before
        assert slot.lstat().st_ino == stage_before
    if cut == "journal-sync":
        assert b"SIGKILL at SQLite sync" in killed.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            RestoreApplyingReader.open(path, REPO)
    else:
        with RestoreApplyingReader.open(path, REPO) as reader:
            status = reader.inspect_application(SPACE, KEY)
            assert status.acknowledged == ordinal + (cut == "restore-action-committed")
            if cut != "restore-action-committed":
                assert status.classification is (
                    PairClass.POST if moved else PairClass.PRE
                )
    with RestoreApplyingStore.open(path, REPO) as recovered:
        result = step(recovered, serial)
        assert begin(recovered, confirm).progress.serial == 2
        assert recovered.workspace(SPACE).cursor == expected.cursor
        assert result.pair.ordinal == ordinal
        assert step(recovered, serial) == result
    assert (live.lstat().st_ino if live.exists() else None) == stage_before
    assert (slot.lstat().st_ino if slot.exists() else None) == live_before
    with RestoreApplyingReader.open(path, REPO) as reader:
        assert reader.inspect_pair(SPACE, KEY, ordinal) == result.pair


def test_acknowledgment_requires_ordered_immutable_proof(operation):
    store, path, _, original, _, _, confirm = operation
    begin(store, confirm)
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO restore_operation_event VALUES(?,3,'apply-ack','applying',NULL)",
                (original.identity.raw,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO restore_applied_pair VALUES(?,1,3,zeroblob(32),zeroblob(32),zeroblob(32),x'01')",
                (original.identity.raw,),
            )
    step(store, 2)
    with closing(prepared.plans.connect(path)) as db:
        for statement in (
            "DELETE FROM restore_applying",
            "DELETE FROM restore_applied_pair",
            "UPDATE restore_applying SET actions=0",
            "UPDATE restore_applied_pair SET wire=x'01'",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(statement)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_confirmation_survives_death_before_the_reply(operation):
    store, path, work, original, _, _, confirm = operation
    live_inode = (work / "convert").stat().st_ino
    worker = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_applying_store import RestoreApplyingReader, RestoreApplyingStore
repo, space = RepositoryId(b'r'*32), WorkspaceId(b'w'*16)
path, key = Path(sys.argv[1]), b'original restore'
with RestoreApplyingReader.open(path, repo) as reader:
    prepared = reader.inspect_prepared(space, key)
decision = RestoreConfirmation(prepared.operation.identity, prepared.staged.identity,
                               prepared.staged.nonce)
with RestoreApplyingStore.open(path, repo) as store:
    def die(event):
        if event == 'restore-applying-committed':
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = die
    store.begin_applying(space, key=key, confirmation=decision, expected_serial=1)
"""
    killed = subprocess.run(
        [sys.executable, "-B", "-c", worker, str(path)],
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr
    assert (work / "convert").stat().st_ino == live_inode
    assert (
        prepared.generation(path, original) / "0"
    ).read_bytes() == b"directory becomes file"
    assert begin(store, confirm).progress.serial == 2
    assert step(store, 2).pair.ordinal == 0
