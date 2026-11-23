import errno
import importlib
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
import test_restore_plan_store as plans
from yeokcham import codec, observation, restore_prepared_store, restore_staged_plan
from yeokcham.attachment_control import (
    AttachmentClaimId,
    AttachmentSealId,
    AttachmentToken,
)
from yeokcham.attachment_writer import AttachmentReceipt
from yeokcham.errors import Code, ContentError
from yeokcham.identities import WorkspaceId
from yeokcham.object_files import StoreError
from yeokcham.restore_operation_progress import OperationPhase
from yeokcham.restore_prepared_store import RestorePreparedReader, RestorePreparedStore

REPO, SPACE = plans.REPO, plans.SPACE
KEY, CHECKPOINT = b"original restore", b"working safety"
probe = plans.probe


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
    yield from make_operation(tmp_path, RestorePreparedStore)


def make_operation(tmp_path, writer):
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
    with writer.initialize(path, REPO) as store:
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


@pytest.mark.parametrize("cut", ["initial", "intermediate"])
def test_restore_observation_budget_refuses_before_building_stage(
    operation, monkeypatch, cut
):
    store, _, work, op, _, _, _ = operation
    with store._metadata._connection() as db:
        _, inputs = restore_prepared_store._stage_inputs(
            store._metadata, db, op, CHECKPOINT
        )
    prefix = restore_staged_plan._observation_prefix(inputs)
    header = restore_staged_plan._control_items(
        [*prefix, None, None, 0, 0, restore_staged_plan._LIMITS, []]
    )
    # The endpoints fit 92 entry items. Adding new/ before removing remove/
    # pushes the intermediate observation above that threshold.
    cap = 1 if cut == "initial" else header + 92
    monkeypatch.setattr(restore_staged_plan, "_MAX_ITEMS", cap)

    def no_stage(*_):
        pytest.fail("over-budget restore entered the private stage builder")

    monkeypatch.setattr(restore_prepared_store.PrivateStage, "build", no_stage)
    qualifier = "intermediate " if cut == "intermediate" else ""
    with pytest.raises(
        ContentError, match=f"{qualifier}observation exceeds"
    ) as refused:
        stage(store)
    assert refused.value.code is Code.RESOURCE_LIMIT
    assert (work / "remove" / "only-copy").read_bytes() == b"precious"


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


def test_stage_change_during_live_survey_blocks_prepared(operation, monkeypatch):
    from yeokcham import restore_prepared_store

    store, path, work, original, expected, _, _ = operation
    staged = stage(store)
    slot = generation(path, original) / "2"
    attached = restore_prepared_store.observe_attached

    def change_during_survey(*args, **kwargs):
        slot.write_bytes(b"unexpected staged bytes")
        return attached(*args, **kwargs)

    monkeypatch.setattr(
        restore_prepared_store, "observe_attached", change_during_survey
    )
    with pytest.raises(ContentError, match="native stage changed") as refusal:
        prepare(store, staged)
    assert refusal.value.code is Code.INTEGRITY
    assert store.workspace(SPACE) == expected
    assert slot.read_bytes() == b"unexpected staged bytes"
    assert (work / "f").read_bytes() == b"unsaved"


def test_stage_sync_failure_leaves_same_plan_available_for_retry(
    operation, monkeypatch
):
    store, path, work, original, expected, _, _ = operation
    staged = stage(store)
    slot = generation(path, original) / "2"
    normal = os.fsync
    refused = []

    def fail_one_stage_file(fd):
        if os.readlink(f"/proc/self/fd/{fd}") == str(slot):
            refused.append(fd)
            raise OSError(errno.EIO, "injected stage sync failure")
        return normal(fd)

    with monkeypatch.context() as patches:
        patches.setattr(os, "fsync", fail_one_stage_file)
        with pytest.raises(StoreError, match="StorageIO"):
            prepare(store, staged)
    assert refused
    assert store.workspace(SPACE) == expected
    assert slot.read_bytes() == b"target executable"
    assert (work / "f").read_bytes() == b"unsaved"
    assert prepare(store, staged).reserved_sequence == expected.next_sequence


def test_preserved_executable_bit_does_not_admit_unsafe_stage_permissions(operation):
    store, path, work, original, expected, _, _ = operation
    staged = stage(store)
    slot = generation(path, original) / "2"
    slot.chmod(0o4700)
    with pytest.raises(ContentError, match="staged permissions") as refusal:
        prepare(store, staged)
    assert refusal.value.code is Code.INTEGRITY
    assert store.workspace(SPACE) == expected
    assert slot.read_bytes() == b"target executable"
    assert (work / "f").read_bytes() == b"unsaved"


def test_prepared_reservation_is_exclusive_and_rechecks_after_pause(operation):
    store, path, work, original, expected, retained, baseline = operation
    staged = stage(store)
    other_key = b"competing target"
    # Select a different Save from the same Space under a second Plan.
    attachment = original.plan.intent
    store.record_plan(
        expected=expected,
        attachment=AttachmentReceipt(
            AttachmentClaimId(attachment.attachment_claim),
            AttachmentSealId(attachment.attachment_seal),
        ),
        target=baseline.capture,
        target_state=baseline.snapshot,
        key=other_key,
    )
    other = store.start_operation(SPACE, key=other_key)
    store.retain_state(SPACE, key=other_key, capture_key=CHECKPOINT, expected_serial=0)
    other_stage = store.stage_restore(
        SPACE,
        key=other_key,
        capture_key=CHECKPOINT,
        expected_serial=other.progress.serial,
    )

    assert store.pause_operation(SPACE, key=KEY, expected_serial=0).progress.serial == 1
    with pytest.raises(StoreError, match="Stale"):
        prepare(store, staged, 1)
    assert store.retry_operation(SPACE, key=KEY, expected_serial=1).progress.serial == 2
    prepared = prepare(store, staged, 2)
    assert stage(store) == staged
    assert prepared.operation.progress.serial == 3
    with pytest.raises(StoreError, match="Busy"):
        store.prepare_restore(
            SPACE, key=other_key, plan=other_stage.identity, expected_serial=0
        )
    with pytest.raises(StoreError, match="Stale"):
        store.retry_operation(SPACE, key=KEY, expected_serial=3)
    independent = WorkspaceId(b"i" * 16)
    store.register_workspace(independent)
    assert plans.save(store, b"independent", b"another Space", independent).changed
    assert (work / "f").read_bytes() == b"unsaved"
    with RestorePreparedReader.open(path, REPO) as reader:
        assert reader.inspect_prepared(SPACE, other_key) is None
        assert reader.inspect_retention(SPACE, KEY, CHECKPOINT) == retained


def test_prepared_requires_matching_event_in_same_sql_commit(operation):
    store, path, _, original, expected, _, _ = operation
    staged = stage(store)
    with closing(plans.connect(path)) as db:
        db.execute("BEGIN")
        db.execute(
            "INSERT INTO restore_prepared VALUES(?,?,?,?,?)",
            (
                original.identity.raw,
                SPACE.raw,
                staged.identity.raw,
                1,
                expected.next_sequence,
            ),
        )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO restore_operation_event VALUES(?,1,'retry','pending-preparation',NULL)",
                (original.identity.raw,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("COMMIT")
        db.execute("ROLLBACK")
    assert store.workspace(SPACE) == expected
    assert prepare(store, staged).operation.progress.serial == 1


def test_zero_action_prepared_verifies_scope_without_reserving_save(tmp_path):
    path, live, stage_parent = (tmp_path / name for name in ("store", "live", "stage"))
    live.mkdir(mode=0o700)
    stage_parent.mkdir(mode=0o700)
    with RestorePreparedStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        attachment = store.attach(
            SPACE,
            parent=live,
            staging=stage_parent,
            leaf=b"report",
            key=b"attach",
            token=AttachmentToken(b"t" * 16),
        )
        target = plans.save(store, b"exact", b"baseline and target")
        work = live / "report"
        (work / "f").write_bytes(b"exact")
        expected = store.workspace(SPACE)
        store.record_plan(
            expected=expected,
            attachment=attachment,
            target=target.capture,
            target_state=target.snapshot,
            key=KEY,
        )
        store.start_operation(SPACE, key=KEY)
        store.retain_state(SPACE, key=KEY, capture_key=CHECKPOINT, expected_serial=0)
        staged = stage(store)
        assert staged.actions == ()
        prepared = prepare(store, staged)
        assert prepared.reserved_sequence is None
        assert store.workspace(SPACE) == expected
        (work / "another file").write_bytes(b"new ordinary work")
        with RestorePreparedReader.open(path, REPO) as reader:
            assert reader.inspect_prepared(SPACE, KEY) == prepared
            assert reader.inspect_recovery(SPACE, KEY).blocker == "stage-unverified"
        assert prepare(store, staged) == prepared
        assert (work / "another file").read_bytes() == b"new ordinary work"


def test_alias_of_actual_symlink_original_refuses_staging(operation):
    store, path, work, original, _, _, _ = operation
    original_link = work / "convert" / "original-link"
    alias = work / "alias"
    os.link(original_link, alias, follow_symlinks=False)
    store.retain_state(SPACE, key=KEY, capture_key=b"aliased", expected_serial=0)
    with pytest.raises(ContentError, match="aliased") as refusal:
        stage(store, capture=b"aliased")
    assert refusal.value.code is Code.INVALID_CONTENT
    assert original_link.lstat().st_ino == alias.lstat().st_ino
    assert not generation(path, original).exists()


def test_relocated_store_cannot_stage_inside_the_excluded_git_tree(operation):
    _, path, work, original, _, _, _ = operation
    ignored = work / ".git"
    ignored.mkdir()
    embedded = ignored / "private-store"
    path.rename(embedded)
    with (
        RestorePreparedStore.open(embedded, REPO) as relocated,
        pytest.raises(StoreError, match="RecoveryRequired"),
    ):
        stage(relocated)
    assert not (embedded / "staging").exists()
    assert not generation(embedded, original).exists()
    assert (work / "f").read_bytes() == b"unsaved"


@pytest.mark.parametrize(
    "cut",
    [
        "restore-stage-before-commit",
        "restore-stage-committed",
        "prepared-journal-sync",
        "restore-prepared-committed",
    ],
)
def test_process_death_resolves_original_stage_and_prepared_keys(
    operation, tmp_path, probe, cut
):
    store, path, work, original, expected, _, _ = operation
    original_stat = (work / "f").stat()
    env = os.environ.copy()
    staged = None
    if cut.startswith(("prepared", "restore-prepared")):
        staged = stage(store)
    if cut == "prepared-journal-sync":
        fault = tmp_path / "commit.so"
        importlib.import_module("persistent_attachment_boundaries").compile_faults(
            fault
        )
        env.update(
            LD_PRELOAD=str(fault),
            M1B1_FAULT_FILE=str(path / "metadata.sqlite3-journal"),
            M1B1_FAULT_MODE="kill-sync",
        )
    worker = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.restore_prepared_store import RestorePreparedStore
from yeokcham.restore_staged_plan import StagedPlanId
with RestorePreparedStore.open(Path(sys.argv[1]), RepositoryId(b"r" * 32)) as store:
    def interrupt(event):
        if event == sys.argv[2]:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = interrupt
    space = WorkspaceId(b"w" * 16)
    if len(sys.argv) == 4:
        store.prepare_restore(space, key=b"original restore",
                              plan=StagedPlanId.from_hex(sys.argv[3]), expected_serial=0)
    else:
        store.stage_restore(space, key=b"original restore",
                            capture_key=b"working safety", expected_serial=0)
"""
    command = [sys.executable, "-B", "-c", worker, str(path), cut]
    if staged is not None:
        command.append(staged.identity.hex())
    stopped = subprocess.run(
        command, capture_output=True, check=False, env=env, timeout=30
    )
    assert stopped.returncode == -signal.SIGKILL, stopped.stderr
    if cut == "prepared-journal-sync":
        assert b"SIGKILL at SQLite sync" in stopped.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            RestorePreparedReader.open(path, REPO)
    leaves = generation(path, original)
    original_candidates = tuple(leaves.parent.glob("candidate-*"))
    with RestorePreparedStore.open(path, REPO) as reopened:
        with closing(plans.connect(path)) as db:
            prior_prepared = db.execute(
                "SELECT serial FROM restore_prepared"
            ).fetchall()
            assert prior_prepared == (
                [(1,)] if cut == "restore-prepared-committed" else []
            )
            if not prior_prepared:
                assert reopened.workspace(SPACE) == expected
        recovered_stage = stage(reopened)
        if staged is not None:
            assert recovered_stage == staged
        if cut == "restore-stage-committed":
            assert not leaves.exists() and len(original_candidates) == 1
        recovered = prepare(reopened, recovered_stage)
        assert reopened.workspace(SPACE).next_sequence == expected.next_sequence + 1
    if cut == "restore-stage-before-commit":
        assert len(original_candidates) == 1 and original_candidates[0].exists()
    assert (leaves / "2").read_bytes() == b"target executable"
    assert (work / "f").stat().st_ino == original_stat.st_ino
    assert (work / "f").read_bytes() == b"unsaved"
    with RestorePreparedReader.open(path, REPO) as reader:
        assert reader.verify_prepared(SPACE, KEY) == recovered
