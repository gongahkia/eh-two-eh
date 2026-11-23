"""Qualify explicitly confirmed copy-out Recovery across native and SQL boundaries."""

import errno
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager

import pytest
import test_copy_out_applying_store as applying
import test_copy_out_completed_store as completion
import test_copy_out_materialized_store as materialized
import test_copy_out_prepared_store as prepared
import test_copy_out_stage_store as stages
import test_restore_plan_store as saves
from yeokcham.copy_out_cleanup_store import CleanedCopyOut
from yeokcham.copy_out_completed_store import PausedCopyOutCompletion
from yeokcham.copy_out_recovery_store import (
    CopyOutRecoveryId,
    CopyOutRecoveryReader,
    CopyOutRecoveryStore,
)
from yeokcham.errors import ContentError
from yeokcham.object_files import StoreError

REPO, SPACE, KEY = stages.REPO, stages.SPACE, stages.KEY
probe = stages.probe


@contextmanager
def paused(root, phase):
    if phase == "publication":
        with stages.planned(root, store_type=CopyOutRecoveryStore) as data:
            store, path, live, dest, target, recorded = data
            staged = stages.stage(store, recorded)
            prepared.prepare(store, recorded)
            applying.begin(store, recorded)
            dest.mkdir()
            with pytest.raises(StoreError, match="DestinationExists"):
                applying.publish(store, recorded)
            dest.rmdir()
            yield store, path, live, dest, target, recorded, staged, None
    elif phase == "materialization":
        with materialized.published(root, store_type=CopyOutRecoveryStore) as data:
            store, path, live, dest, target, recorded, staged, _ = data
            (dest / "f").write_bytes(b"changed before Materialized")
            with pytest.raises(StoreError, match="RecoveryRequired"):
                materialized.materialize(store, recorded)
            (dest / "f").write_bytes((target / "f").read_bytes())
            yield store, path, live, dest, target, recorded, staged, None
    else:
        with completion.ready(root, store_type=CopyOutRecoveryStore) as data:
            store, path, live, dest, target, recorded, staged, _, proof = data
            original_result = None
            if phase == "completion":
                original_result = completion.commit(store, recorded)
            pinned = path / "objects" / proof.state.hex()
            aside = root / "held State"
            pinned.rename(aside)
            method = completion.commit if phase == "result" else completion.complete
            with pytest.raises(StoreError, match="RecoveryRequired"):
                method(store, recorded)
            aside.rename(pinned)
            yield store, path, live, dest, target, recorded, staged, original_result


def preview(store, recorded, **args):
    return store.prepare_copy_out_recovery(
        SPACE, key=KEY, plan=recorded.identity, **args
    )


def confirm(store, recorded, intent):
    return store.recover_copy_out(
        SPACE, key=KEY, plan=recorded.identity, intent=intent.identity
    )


@pytest.mark.parametrize(
    "phase", ("publication", "materialization", "result", "completion")
)
def test_recovery_preserves_pause_history_and_transfers_only_original_owner(
    tmp_path, phase
):
    with paused(tmp_path, phase) as data:
        store, path, live, dest, target, recorded, staged, original_result = data
        initial = store.workspace(SPACE)
        binding = prepared.identities(dest) if dest.exists() else None
        if phase == "completion":
            dest.rename(dest.with_name("later location"))
        plan = preview(store, recorded)
        assert plan.phase == phase and plan.generation == 1
        assert preview(store, recorded) == plan
        assert store.workspace(SPACE) == initial
        with CopyOutRecoveryReader.open(path, REPO) as reader:
            assert reader.inspect_copy_out_recovery(SPACE, KEY) == plan
            expected = (
                None
                if original_result is None
                else PausedCopyOutCompletion(original_result)
            )
            assert reader.inspect_copy_out_completed(SPACE, KEY) == expected
        with pytest.raises(StoreError, match="latest exact intent"):
            store.recover_copy_out(
                SPACE,
                key=KEY,
                plan=recorded.identity,
                intent=CopyOutRecoveryId(b"x" * 32),
            )
        recovered = confirm(store, recorded, plan)
        if original_result is not None:
            assert recovered.completed.result == original_result
        assert recovered.intent == plan
        assert completion.commit(store, recorded) == recovered.completed.result
        assert completion.complete(store, recorded) == recovered.completed
        assert confirm(store, recorded, plan) == recovered
        assert (live / "f").read_bytes() == b"later live work"
        assert store.workspace(SPACE) == initial
        if phase != "completion":
            assert stages.inventory(dest) == stages.inventory(target)
            if binding is not None:
                assert prepared.identities(dest) == binding
        completion.assert_owner(path, recorded, staged, completed=True)
        with closing(saves.connect(path)) as db:
            assert db.execute("SELECT * FROM copy_out_active_pause").fetchall() == []
            assert db.execute(
                f"SELECT plan FROM copy_out_{phase}_pause_history"
            ).fetchall() == [(recorded.identity.raw,)]
        with CopyOutRecoveryReader.open(path, REPO) as reader:
            assert reader.inspect_copy_out_recovery(SPACE, KEY) == recovered
            assert reader.inspect_copy_out_completed(SPACE, KEY) == recovered.completed


@pytest.mark.parametrize("phase", ("materialization", "result"))
def test_relocated_recovery_requires_the_exact_owned_root_and_preserves_replacement(
    tmp_path, phase
):
    with paused(tmp_path, phase) as data:
        store, path, _, dest, _, recorded, staged, _ = data
        other = dest.parent.with_name("moved parent")
        dest.parent.rename(other)
        relocated = other / dest.name
        dest.parent.mkdir()
        dest.mkdir(mode=0o700)
        stages.locator(dest).parent.mkdir(mode=0o700)
        stages.locator(dest).write_bytes(staged.claim.encode())
        stages.locator(dest).chmod(0o400)
        (dest / "foreign").write_bytes(b"foreign replacement")
        if phase == "result":
            (relocated / "f").write_bytes(b"later work after Materialized")
        original = stages.inventory(relocated)
        foreign = prepared.identities(dest)
        with pytest.raises(StoreError, match="RecoveryRequired"):
            preview(store, recorded)
        with pytest.raises(StoreError, match="RecoveryRequired"):
            preview(store, recorded, destination=dest)
        with pytest.raises(StoreError, match="RecoveryRequired"):
            preview(store, recorded, destination=dest.parent / "unknown")
        intent = preview(store, recorded, destination=relocated)
        assert intent.placement.destination == bytes(relocated)
        assert intent.plan == recorded.identity
        recovered = confirm(store, recorded, intent)
        assert recovered.completed.result.destination == recorded.plan.destination
        assert prepared.identities(dest) == foreign
        assert (dest / "foreign").read_bytes() == b"foreign replacement"
        assert stages.inventory(relocated) == original
        assert store.clean_copy_out(
            SPACE, key=KEY, plan=recorded.identity
        ) == CleanedCopyOut(recovered.completed)
        assert not stages.locator(relocated).parent.exists()
        assert stages.locator(dest).read_bytes() == staged.claim.encode()
        completion.assert_owner(path, recorded, staged, completed=True)


def test_changed_preview_can_be_superseded_and_old_confirmation_refuses(tmp_path):
    with paused(tmp_path, "materialization") as data:
        store, path, _, dest, target, recorded, _, _ = data
        first = preview(store, recorded)
        (dest / "f").write_bytes(b"changed after preview")
        with pytest.raises(ContentError, match="exact Save"):
            confirm(store, recorded, first)
        assert (dest / "f").read_bytes() == b"changed after preview"
        with closing(saves.connect(path)) as db:
            assert (
                db.execute("SELECT * FROM copy_out_recovery_confirmation").fetchall()
                == []
            )
            with pytest.raises(sqlite3.IntegrityError, match="confirmed paused"):
                db.execute(
                    "INSERT INTO copy_out_recovered VALUES(?,?,?,?,?)",
                    (recorded.identity.raw, 1, first.identity.raw, None, b"x" * 32),
                )
        (dest / "f").write_bytes((target / "f").read_bytes())
        second = preview(store, recorded, after=1)
        assert second.generation == 2 and second.identity != first.identity
        with pytest.raises(StoreError, match="latest exact intent"):
            confirm(store, recorded, first)
        assert confirm(store, recorded, second).intent == second


_RETRY = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.copy_out_recovery_store import CopyOutRecoveryId,CopyOutRecoveryStore
from yeokcham.identities import RepositoryId, WorkspaceId
with CopyOutRecoveryStore.open(Path(sys.argv[1]),RepositoryId(b'r'*32),timeout=5) as store:
    def stop(event):
        if event == sys.argv[4]:
            if sys.argv[5]=='journal':
                os.environ['M1B1_FAULT_FILE']=str(Path(sys.argv[1])/'metadata.sqlite3-journal')
                os.environ['M1B1_FAULT_MODE']='kill-sync'
            else:
                os.kill(os.getpid(),signal.SIGKILL)
    store._metadata.fault=stop
    store.recover_copy_out(WorkspaceId(b'w'*16),key=b'original copy-out',
                          plan=CopyOutPlanId.from_hex(sys.argv[2]),
                          intent=CopyOutRecoveryId.from_hex(sys.argv[3]))
"""


@pytest.mark.parametrize(
    "boundary,confirmed,published,completed,journal",
    (
        ("copy-out-recovery-confirmation-before-commit", False, False, False, False),
        ("copy-out-recovery-confirmation-committed", True, False, False, False),
        ("copy-out-publication-renamed", True, True, False, False),
        ("copy-out-recovery-inputs-verified", True, True, False, False),
        ("copy-out-recovered-before-commit", True, True, False, False),
        ("copy-out-recovery-confirmation-before-commit", False, False, False, True),
        ("copy-out-recovered-before-commit", True, True, False, True),
        ("copy-out-recovered-committed", True, True, True, False),
    ),
)
def test_recovery_replays_after_kill_without_second_publication(
    tmp_path, probe, boundary, confirmed, published, completed, journal
):
    with paused(tmp_path, "publication") as data:
        store, path, _, dest, target, recorded, staged, _ = data
        draft = preview(store, recorded)
        source = stages.path_for(path, staged.claim.token)
        identities = prepared.identities(source)
        child = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                _RETRY,
                str(path),
                recorded.identity.hex(),
                draft.identity.hex(),
                boundary,
                "journal" if journal else "event",
            ],
            capture_output=True,
            check=False,
            timeout=30,
            env=applying.fault_environment(tmp_path, probe, "kill-sync")
            if journal
            else None,
        )
        assert child.returncode == -signal.SIGKILL, child.stderr
        if journal:
            assert b"SIGKILL at SQLite sync" in child.stderr
            with pytest.raises(StoreError, match="RecoveryRequired"):
                CopyOutRecoveryReader.open(path, REPO)
        assert dest.exists() is published and source.exists() is not published
        with CopyOutRecoveryStore.open(path, REPO), closing(saves.connect(path)) as db:
            for table, expected in (
                ("copy_out_recovery_confirmation", confirmed),
                ("copy_out_recovered", completed),
                ("copy_out_completed", completed),
            ):
                assert bool(db.execute(f"SELECT * FROM {table}").fetchall()) is expected
        result = confirm(store, recorded, draft)
        assert confirm(store, recorded, draft) == result
        assert prepared.identities(dest) == identities
        assert stages.inventory(dest) == stages.inventory(target)
        completion.assert_owner(path, recorded, staged, completed=True)


def test_replayed_confirmation_is_sealed_before_publication(tmp_path, monkeypatch):
    with paused(tmp_path, "publication") as data:
        store, path, _, dest, _, recorded, staged, _ = data
        plan = preview(store, recorded)

        def lose_response(event):
            if event == "copy-out-recovery-confirmation-committed":
                raise OSError(errno.EIO, "confirmation response lost")

        store._metadata.fault = lose_response
        with pytest.raises(StoreError, match="UncertainCommit"):
            confirm(store, recorded, plan)
        store._metadata.fault = None

        def fail_to_sync():
            raise StoreError("UncertainCommit", "database sync failed")

        with monkeypatch.context() as patch:
            patch.setattr(store._metadata, "_seal_database", fail_to_sync)
            with pytest.raises(StoreError, match="database sync failed"):
                confirm(store, recorded, plan)
        assert stages.path_for(path, staged.claim.token).is_dir() and not dest.exists()
        assert confirm(store, recorded, plan).intent == plan
