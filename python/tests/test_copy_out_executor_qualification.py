"""Independent copy-out evidence for the historical asset and interruption cases."""

import os
import signal
import subprocess
import sys
from shutil import copy2

import pytest
import test_copy_out_applying_store as applying
import test_copy_out_completed_store as completion
import test_copy_out_materialized_store as materialized
import test_copy_out_prepared_store as prepared
import test_copy_out_stage_store as stages
import test_restore_executor_qualification as executor
import test_restore_symlink_qualification as symlinks
from yeokcham.copy_out_cleanup_store import CleanedCopyOut
from yeokcham.copy_out_recovery_store import CopyOutRecoveryStore
from yeokcham.object_files import StoreError

REPO, SPACE = stages.REPO, stages.SPACE
asset = symlinks.asset


def plan_and_begin(store, saved, destination, key):
    plan = store.plan_copy_out(
        saved.capture, target_state=saved.snapshot, destination=destination, key=key
    )
    staged = stages.stage(store, plan, key)
    prepared.prepare(store, plan, key)
    applying.begin(store, plan, key)
    return plan, staged


def finish(store, plan, key):
    applying.publish(store, plan, key)
    materialized.materialize(store, plan, key)
    completion.commit(store, plan, key)
    done = completion.complete(store, plan, key)
    assert store.clean_copy_out(SPACE, key=key, plan=plan.identity) == CleanedCopyOut(
        done
    )
    return done


@pytest.mark.parametrize("shape", ("linear", "branching"))
def test_copy_out_preserves_every_historical_save_occurrence(tmp_path, asset, shape):
    pristine, manifest, generator, runner = asset
    with executor.attached(tmp_path / shape, store_type=CopyOutRecoveryStore) as (
        store,
        path,
        work,
        attachment,
    ):
        symlinks.populate(work, pristine)
        first = symlinks.save_sample(store, work, tmp_path / "node-0", b"node-0")
        assert first.snapshot.hex() == symlinks.HISTORICAL_STATE
        history = [first]
        manifests = [manifest]
        parent_ids = [None]
        for node in range(1, 5):
            if shape == "branching" and node in (2, 4):
                anchor = executor.stage(
                    store, path, work, attachment, first, f"anchor-{node}".encode()
                )
                anchor.prepare()
                symlinks.run_to_done(anchor, anchor.apply_all())
                parent_ids.append(first.capture.sequence)
            else:
                parent_ids.append(history[-1].capture.sequence)
            if shape == "branching" and node == 3:
                filename = os.fsdecode(symlinks.TARGET)
                copy2(pristine / filename, work / filename)
                current = manifest
            else:
                current = runner.edit(work, manifest, node)
            name = f"node-{node}"
            history.append(
                symlinks.save_sample(store, work, tmp_path / name, name.encode())
            )
            manifests.append(current)

        if shape == "branching":
            assert (
                history[3].snapshot == first.snapshot
                and history[3].capture != first.capture
            )
        assert executor.rows(path, "SELECT seq,parent FROM save ORDER BY seq") == [
            (item.capture.sequence, parent)
            for item, parent in zip(history, parent_ids, strict=True)
        ]
        source = prepared.identities(work)
        before = store.workspace(SPACE)
        unchanged = executor.rows(path, "SELECT * FROM save ORDER BY seq")
        exports = tmp_path / "exports"
        exports.mkdir()
        for index, (saved, expected) in enumerate(zip(history, manifests, strict=True)):
            destination = exports / str(index)
            key = f"export-{index}".encode()
            plan, staged = plan_and_begin(store, saved, destination, key)
            candidate = stages.path_for(path, staged.claim.token)
            symlinks.verify_live(candidate, expected, generator)
            native = prepared.identities(candidate)
            result = finish(store, plan, key)
            assert result.result.target == saved.capture
            symlinks.verify_live(destination, expected, generator)
            assert not candidate.exists()
            assert prepared.identities(destination) == {
                name: identity
                for name, identity in native.items()
                if name.split(b"/", 1)[0] != b".yeokcham-v2"
            }
            completion.assert_owner(path, plan, staged, completed=True)
        assert store.workspace(SPACE) == before
        assert prepared.identities(work) == source
        assert executor.rows(path, "SELECT * FROM save ORDER BY seq") == unchanged


_WORKER = """
import os
import signal
import sys
from pathlib import Path
from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.copy_out_recovery_store import CopyOutRecoveryStore
from yeokcham.identities import RepositoryId, WorkspaceId
with CopyOutRecoveryStore.open(Path(sys.argv[1]), RepositoryId(b'r'*32), timeout=5) as store:
    def stop(event):
        if event=='copy-out-publication-renamed':
            os.kill(os.getpid(),signal.SIGKILL)
    store._metadata.fault=stop
    store.publish_copy_out(WorkspaceId(b'w'*16),key=b'fresh',plan=CopyOutPlanId.from_hex(sys.argv[2]))
"""


@pytest.mark.parametrize("drift", (False, True))
def test_historical_single_save_after_rename_before_ack(tmp_path, asset, drift):
    pristine, manifest, generator, runner = asset
    action_dir = tmp_path / "dune_actions"
    action_dir.mkdir()
    with executor.attached(action_dir / "single", store_type=CopyOutRecoveryStore) as (
        store,
        path,
        work,
        _,
    ):
        symlinks.populate(work, pristine)
        saved = symlinks.save_sample(store, work, action_dir / "retained", b"save")
        assert saved.snapshot.hex() == symlinks.HISTORICAL_STATE
        runner.edit(work, manifest, -1)
        dest = action_dir / "export"
        plan, staged = plan_and_begin(store, saved, dest, b"fresh")
        candidate = stages.path_for(path, staged.claim.token)
        symlinks.verify_live(candidate, manifest, generator)
        staged_identity = prepared.identities(candidate)
        child = subprocess.run(
            [sys.executable, "-B", "-c", _WORKER, str(path), plan.identity.hex()],
            env=os.environ | {"TMPDIR": str(action_dir)},
            capture_output=True,
            timeout=30,
            check=False,
        )
        assert child.returncode == -signal.SIGKILL, child.stderr
        assert not candidate.exists() and prepared.identities(dest) == staged_identity
        assert executor.rows(path, "SELECT * FROM copy_out_published") == []
        symlinks.verify_live(dest, manifest, generator)
        if drift:
            installed = dest / "fixture-link"
            retained = action_dir / "original link"
            installed.rename(retained)
            os.symlink(symlinks.WRONG_TARGET, os.fsencode(installed))
            with pytest.raises(StoreError, match="RecoveryRequired"):
                applying.publish(store, plan, b"fresh")
            assert os.readlink(os.fsencode(installed)) == symlinks.WRONG_TARGET
            assert os.readlink(os.fsencode(retained)) == symlinks.TARGET
            assert executor.rows(
                path, "SELECT code FROM copy_out_publication_pause"
            ) == [("RecoveryRequired",)]
            assert executor.rows(
                path, "SELECT owner_kind,operation,root FROM copy_out_root_pin"
            ) == [("pending", staged.claim.operation.raw, saved.snapshot.raw)]
            assert executor.rows(path, "SELECT * FROM copy_out_materialized") == []
            installed.rename(action_dir / "later link")
            retained.rename(installed)
            intent = store.prepare_copy_out_recovery(
                SPACE, key=b"fresh", plan=plan.identity
            )
            assert intent.mode == "installed"
            store.recover_copy_out(
                SPACE, key=b"fresh", plan=plan.identity, intent=intent.identity
            )
        done = finish(store, plan, b"fresh")
        assert done.result.target == saved.capture
        symlinks.verify_live(dest, manifest, generator)
        completion.assert_owner(path, plan, staged, completed=True)
