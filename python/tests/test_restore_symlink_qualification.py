"""Exercise the historical asset-8192-8 fixture through the Python executor."""

import importlib
import os
import shutil
from pathlib import Path

import pytest
import test_restore_executor_qualification as executor
import test_restore_prepared_store as prepared
from yeokcham import codec

probe = executor.probe

TARGET = b"d0-000/d1-000/d2-000/file-0000000.ts"
HISTORICAL_MANIFEST = "969a9861f211bda77efa5d74158ff60bb11ce322c063ad455ed551e2022d319f"
HISTORICAL_STATE = "c12b2f7fbfe29e53e4accdf369c4c02b1edf44c2f431bcd9a8b3dfb0079089f3"
WRONG_TARGET = b"x" + TARGET[1:]


@pytest.fixture
def asset(tmp_path, monkeypatch):
    tools = Path(__file__).resolve().parents[2] / "tools"
    monkeypatch.syspath_prepend(str(tools))
    generator = importlib.import_module("benchmark_fixture")
    runner = importlib.import_module("benchmark_runner")
    original = tmp_path / "asset"
    manifest = generator.generate(original, 8192, 8, "asset", attributes=True)
    assert manifest["tree_sha256"] == HISTORICAL_MANIFEST
    assert len(manifest["entries"]) == 34
    assert os.readlink(os.fsencode(original / "fixture-link")) == TARGET
    return original, manifest, generator, runner


def verify_live(work, manifest, generator):
    actual = [
        entry
        for entry in generator.inventory(work)
        if entry["path"].split("/", 1)[0] != ".yeokcham-v2"
    ]
    assert actual == manifest["entries"]
    assert generator.digest(actual) == manifest["tree_sha256"]
    assert os.readlink(os.fsencode(work / "fixture-link")) == TARGET


def populate(work, pristine):
    for entry in pristine.iterdir():
        dest = work / entry.name
        if not entry.is_symlink() and entry.is_dir():
            shutil.copytree(entry, dest, symlinks=True)
        else:
            shutil.copy2(entry, dest, follow_symlinks=False)


def save_sample(store, work, replica, key):
    shutil.copytree(
        work, replica, symlinks=True, ignore=shutil.ignore_patterns(".yeokcham-v2")
    )
    result = prepared.save_directory(store, replica, key)
    assert result.changed
    return result


def run_to_done(restore, serial):
    assert restore.materialize(serial).proof is not None
    assert restore.commit(serial + 1).receipt is not None
    assert restore.complete(serial + 2).receipt is not None
    assert restore.rows("SELECT cursor FROM space") == [(restore.target.sequence,)]
    assert restore.rows(
        "SELECT serial,target_state FROM restore_committed WHERE operation=?",
        restore.operation.identity.raw,
    ) == [(serial + 2, restore.state.raw)]
    assert restore.rows("PRAGMA foreign_key_check") == []
    assert not restore.owner()


def replace_link(work, target):
    link = os.fsencode(work / "fixture-link")
    os.unlink(link)
    os.symlink(target, link)


def apply_with_link_check(restore, *, interrupt=False):
    action_paths = [codec.decode(wire)[5] for wire in restore.staged.actions]
    ordinal = action_paths.index([b"fixture-link"])
    slot = restore.slots / str(ordinal)
    link = restore.work / "fixture-link"
    old_inode, staged_inode = executor.inode(link), executor.inode(slot)
    assert os.readlink(os.fsencode(link)) == WRONG_TARGET
    assert os.readlink(os.fsencode(slot)) == TARGET
    restore.prepare()
    if interrupt:
        restore.begin()
        serial = 2 + ordinal
        for before in range(2, serial):
            assert restore.apply(before).pair is not None
        executor.kill(restore, "apply_next", serial, "restore-action-renamed")
        assert restore.events()[-1][:2] == (serial, "applying")
        assert restore.rows("SELECT count(*) FROM restore_applied_pair") == [(ordinal,)]
        assert (executor.inode(link), executor.inode(slot)) == (staged_inode, old_inode)
        assert os.readlink(os.fsencode(link)) == TARGET
        assert os.readlink(os.fsencode(slot)) == WRONG_TARGET
        result = restore.apply(serial)
        assert result.pair is not None and result.pair.ordinal == ordinal
        assert restore.apply(serial) == result
        assert ordinal == len(action_paths) - 1
        serial += 1
    else:
        serial = restore.apply_all()
    assert (executor.inode(link), executor.inode(slot)) == (staged_inode, old_inode)
    assert os.readlink(os.fsencode(link)) == TARGET
    assert os.readlink(os.fsencode(slot)) == WRONG_TARGET
    return serial, slot


@pytest.mark.parametrize("shape", ("linear", "branching"))
def test_asset_five_node_history_and_interrupted_initial_capture(
    tmp_path, asset, shape
):
    pristine, manifest, generator, runner = asset
    with executor.attached(tmp_path / "history") as (store, path, work, attachment):
        populate(work, pristine)
        first = save_sample(store, work, tmp_path / "node-0", b"node-0")
        assert first.snapshot.hex() == HISTORICAL_STATE
        history, expected = [first], [manifest]
        parents = [None]
        for node in range(1, 5):
            if shape == "branching" and node in (2, 4):
                anchor = executor.stage(
                    store, path, work, attachment, first, f"anchor-{node}".encode()
                )
                anchor.prepare()
                run_to_done(anchor, anchor.apply_all())
                verify_live(work, manifest, generator)
                parents.append(first.capture.sequence)
            else:
                parents.append(history[-1].capture.sequence)
            if shape == "branching" and node == 3:
                filename = os.fsdecode(TARGET)
                shutil.copy2(pristine / filename, work / filename)
                node_manifest = manifest
            else:
                node_manifest = runner.edit(work, manifest, node)
            verify_live(work, node_manifest, generator)
            name = f"node-{node}"
            history.append(save_sample(store, work, tmp_path / name, name.encode()))
            expected.append(node_manifest)

        for node, (target, node_manifest) in enumerate(
            zip(history, expected, strict=True)
        ):
            replace_link(work, WRONG_TARGET)
            restore = executor.stage(
                store, path, work, attachment, target, f"select-{node}".encode()
            )
            if node == 0:
                assert restore.rows(
                    "SELECT seq,parent,snapshot FROM save ORDER BY seq"
                ) == [
                    (save.capture.sequence, parent, save.snapshot.raw)
                    for save, parent in zip(history, parents, strict=True)
                ]
                if shape == "branching":
                    assert first.snapshot == history[3].snapshot
                    assert first.capture != history[3].capture
            serial, slot = apply_with_link_check(restore)
            verify_live(work, node_manifest, generator)
            run_to_done(restore, serial)
            verify_live(work, node_manifest, generator)
            assert os.readlink(os.fsencode(slot)) == WRONG_TARGET

    # The original failure occurred in a fresh initial-capture sample.
    with executor.attached(tmp_path / "sample") as (store, path, work, attachment):
        populate(work, pristine)
        sample = save_sample(store, work, tmp_path / "single-node", b"node-0")
        assert sample.snapshot == first.snapshot
        runner.edit(work, manifest, -1)
        replace_link(work, WRONG_TARGET)
        restore = executor.stage(
            store, path, work, attachment, sample, b"sample-restore"
        )
        serial, slot = apply_with_link_check(restore, interrupt=True)
        verify_live(work, manifest, generator)
        run_to_done(restore, serial)
        assert os.readlink(os.fsencode(slot)) == WRONG_TARGET


def test_changed_installed_symlink_is_refused_before_materialized(tmp_path, asset):
    pristine, manifest, generator, _ = asset
    with executor.attached(tmp_path / "negative") as (store, path, work, attachment):
        populate(work, pristine)
        saved = save_sample(store, work, tmp_path / "negative-node", b"node-0")
        replace_link(work, WRONG_TARGET)
        restore = executor.stage(store, path, work, attachment, saved)
        serial, slot = apply_with_link_check(restore)
        verify_live(work, manifest, generator)
        link = work / "fixture-link"
        kept = tmp_path / "exact-installed-link"
        link.rename(kept)
        os.symlink(b"y" + TARGET[1:], os.fsencode(link))
        assert len(os.readlink(os.fsencode(link))) == len(TARGET)
        paused = restore.materialize(serial)
        assert paused.proof is None
        assert restore.events()[-1] == (
            serial + 1,
            "paused",
            "materialize-pause",
            "target-unverified",
        )
        assert restore.rows("SELECT serial FROM restore_materialized") == []
        assert restore.owner() == [(restore.operation.identity.raw,)]
        assert os.readlink(os.fsencode(link)) == b"y" + TARGET[1:]
        assert os.readlink(os.fsencode(kept)) == TARGET
        assert os.readlink(os.fsencode(slot)) == WRONG_TARGET
