"""Advisory restore preview tests with disposable native roots and stores."""

import multiprocessing
import os
import sqlite3
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
import test_manual_save as manual
import test_observation as observed
import test_private_store as persistence
from hypothesis import given, settings
from hypothesis import strategies as st
from yeokcham import codec, content
from yeokcham.errors import Code
from yeokcham.identities import CaptureId, SnapshotId, WorkspaceId
from yeokcham.observation import ObservationLimits
from yeokcham.private_store import PrivateStore

REPO, WS = persistence.REPO, persistence.WS
source = observed.source
store = persistence.store
store_path = persistence.store_path


def api():
    from yeokcham import restore_preview

    return restore_preview


def save(store, root, key=b"first", workspace=WS):
    return manual.recorded(manual.save(store, root, key, workspace=workspace))


def preview(store, root, recorded, *, expected=None, **kwargs):
    mod = api()
    workspace = recorded.capture.workspace
    return mod.preview_restore(
        store,
        kwargs.pop("repository", REPO),
        workspace,
        os.fsencode(root),
        target=kwargs.pop("target", recorded.capture),
        target_state=kwargs.pop("target_state", recorded.snapshot),
        expected=expected or store.workspace(workspace),
        mode=kwargs.pop("mode", mod.PreviewMode.IN_PLACE),
        **kwargs,
    )


def paths(result):
    assert isinstance(result, api().RestorePreview), result
    return {row.path: row for row in result.changes}


def refused(result, code):
    assert isinstance(result, api().PreviewRefused), result
    assert result.code == code
    return result


def capture_entries(store, specs):
    objects = {}
    files = [
        content.File(name, mode, content.write_content([data], objects.__setitem__))
        for name, mode, data in specs
    ]
    raw_tree = content.encode_tree(files)
    identity = codec.object_id(raw_tree)
    objects[identity] = raw_tree
    raw_snapshot = content.encode_snapshot(content.TreeId(identity.raw))
    snapshot = codec.object_id(raw_snapshot)
    objects[snapshot] = raw_snapshot
    return store.append_capture(
        WS,
        SnapshotId(snapshot.raw),
        objects.get,
        expected=store.workspace(WS),
        key=b"retained",
    )


def test_exact_identical_target_root_binding_and_read_only_metadata(
    store, source, monkeypatch
):
    item = source / "f"
    item.write_bytes(b"same")
    store.register_workspace(WS)
    recorded = save(store, source)
    expected = store.workspace(WS)
    before = persistence.inspect(store.path)
    metadata = store.path / "metadata.sqlite3"
    db_bytes = metadata.read_bytes()
    stamp = item.stat()
    lock_names = sorted((store.path / "locks").iterdir())
    real_connect = sqlite3.connect
    calls = []

    def connect(database, *args, **kwargs):
        if database != ":memory:":
            assert "mode=ro&vfs=unix" in database
            calls.append(database)
        return real_connect(database, *args, **kwargs)

    def unexpected_fsync(*_args):
        pytest.fail("read-only preview tried to flush durable state")

    with monkeypatch.context() as check:
        check.setattr(sqlite3, "connect", connect)
        check.setattr(os, "fsync", unexpected_fsync)
        result = preview(
            store, source, recorded, expected=expected, policy=api().PreviewPolicy.M2_1
        )
    assert len(calls) == 2
    assert result.policy is api().PreviewPolicy.M2_1
    assert result.repository == REPO and result.expected == expected
    assert (
        result.target == recorded.capture and result.target_state == recorded.snapshot
    )
    assert result.baseline_state == result.current_state == recorded.snapshot
    assert result.status == "complete"
    assert paths(result)[(b"f",)].changes == (api().Change.UNCHANGED,)
    ancestry = result.observation.ancestry
    assert ancestry[-1] == (source.stat().st_dev, source.stat().st_ino)
    assert ancestry[-2] == (source.parent.stat().st_dev, source.parent.stat().st_ino)
    assert (
        persistence.inspect(store.path) == before and metadata.read_bytes() == db_bytes
    )
    assert sorted((store.path / "locks").iterdir()) == lock_names
    assert item.stat() == stamp and item.read_bytes() == b"same"


@pytest.mark.parametrize(
    "case,code",
    [
        ("missing", Code.UNAVAILABLE),
        ("wrong-state", "TargetMismatch"),
        ("other-space", "TargetMismatch"),
        ("wrong-repository", "IdentityMismatch"),
        ("stale", "Stale"),
        ("mode", "UnsupportedMode"),
    ],
)
def test_exact_target_and_expected_identity_refusals(store, source, case, code):
    expected = store.register_workspace(WS)
    recorded = save(store, source)
    kwargs = {
        "missing": {"target": CaptureId(WS, 4)},
        "wrong-state": {"target_state": SnapshotId(b"x" * 32)},
        "other-space": {"target": CaptureId(WorkspaceId(b"x" * 16), 0)},
        "wrong-repository": {"repository": type(REPO)(b"x" * 32)},
        "stale": {"expected": expected},
        "mode": {"mode": api().PreviewMode.COPY_OUT},
    }[case]
    refused(preview(store, source, recorded, **kwargs), code)
    assert len(store.history(WS)) == 1


@pytest.mark.parametrize("damage", ["corrupt", "missing"])
def test_target_object_failure(store, source, damage):
    (source / "file").write_bytes(b"historical")
    store.register_workspace(WS)
    recorded = save(store, source)
    old = store.read_snapshot(recorded.capture)[(b"file",)].content
    obj = store.path / "objects" / old.hex()
    if damage == "corrupt":
        obj.chmod(0o600)
        obj.write_bytes(b"broken")
    else:
        obj.unlink()
    code = Code.INVALID_ENCODING if damage == "corrupt" else Code.UNAVAILABLE
    refused(preview(store, source, recorded), code)


def test_empty_target_complete_subtree_and_untracked_obstruction(store, source):
    store.register_workspace(WS)
    empty = save(store, source)
    d = source / "recorded"
    d.mkdir()
    (d / "old").write_bytes(b"old")
    current = save(store, source, b"current")
    (d / "later").write_bytes(b"untracked")
    (d / "old").write_bytes(b"uncaptured")
    diff = preview(store, source, empty)
    by_path = paths(diff)
    assert diff.baseline_state == current.snapshot
    assert diff.status == "blocked"
    assert by_path[(b"recorded",)].changes == (api().Change.REMOVE_SUBTREE,)
    for name in [b"old", b"later"]:
        row = by_path[(b"recorded", name)]
        assert row.covered_by == (b"recorded",)
        assert row.changes == (api().Change.REMOVE_FILE,)
    assert by_path[(b"recorded", b"old")].displaced == api().Displaced.UNCAPTURED
    later = by_path[(b"recorded", b"later")]
    assert later.displaced == api().Displaced.UNTRACKED
    assert later.obstructions == (api().Obstruction.UNTRACKED,)
    assert store.workspace(WS).cursor == current.capture


def test_exact_binary_mode_raw_names_links_and_tree_conversions(store, source):
    store.register_workspace(WS)
    (source / "script").write_bytes(b"\x00\r\n")
    (source / "script").chmod(0o755)
    (source / "file").write_bytes(b"target file")
    (source / "dir").mkdir()
    (source / "dir" / "g").write_bytes(b"inside")
    (source / "new-empty").mkdir()
    (source / "was-link").symlink_to("initial")
    (source / "switch").symlink_to("initial")
    large = bytes(range(256)) * 550
    raw = os.fsencode(source) + b"/raw-\xff"
    with open(raw, "wb") as output:
        output.write(large)
    target = save(store, source)
    (source / "script").chmod(0o600)
    (source / "script").write_bytes(b"new script")
    (source / "file").unlink()
    (source / "file").mkdir()
    (source / "dir" / "g").unlink()
    (source / "dir").rmdir()
    (source / "dir").write_bytes(b"working file")
    (source / "new-empty").rmdir()
    (source / "was-link").unlink()
    (source / "was-link").symlink_to(os.fsdecode(b"later-\xff"))
    (source / "switch").unlink()
    (source / "switch").write_bytes(b"now file")
    os.unlink(raw)
    (source / "extra").write_bytes(b"extra")

    result = preview(store, source, target)
    rows = paths(result)
    C = api().Change
    assert rows[(b"script",)].changes == (C.REPLACE_CONTENT, C.CHANGE_EXECUTABLE_MODE)
    assert rows[(b"script",)].displaced == api().Displaced.UNCAPTURED
    assert rows[(b"file",)].changes == (C.DIRECTORY_TO_FILE,)
    assert rows[(b"dir",)].changes == (C.FILE_TO_DIRECTORY,)
    assert rows[(b"dir", b"g")].covered_by == (b"dir",)
    assert rows[(b"new-empty",)].changes == (C.ADD_DIRECTORY,)
    assert rows[(b"was-link",)].changes == (C.REPLACE_SYMLINK_TARGET,)
    assert rows[(b"switch",)].changes == (C.SYMLINK_TYPE_CONVERSION,)
    assert rows[(b"extra",)].changes == (C.REMOVE_FILE,)
    assert rows[(b"raw-\xff",)].changes == (C.CREATE,)
    assert rows[(b"raw-\xff",)].after.content is not None
    assert rows[(b"raw-\xff",)].after.data is None
    assert len(store.history(WS)) == 1


@pytest.mark.parametrize(
    "name,mode,data,reason",
    [
        (b".git", content.Mode.REGULAR, b"blocked", "RESERVED_PATH"),
        (b".yeokcham-v2", content.Mode.REGULAR, b"blocked", "RESERVED_PATH"),
        (b"a" * 256, content.Mode.REGULAR, b"blocked", "UNSUPPORTED_NAME"),
        (b"link", content.Mode.SYMLINK, b"x\0x", "UNSUPPORTED_SYMLINK"),
        (b"link", content.Mode.SYMLINK, b"", "UNSUPPORTED_SYMLINK"),
        (b"link", content.Mode.SYMLINK, b"x" * 4096, "UNSUPPORTED_SYMLINK"),
        (b".yeokchamignore", content.Mode.REGULAR, b"*.tmp\n", "UNSUPPORTED_IGNORE"),
    ],
)
def test_unsupported_retained_target_classified_without_substitution(
    store, source, name, mode, data, reason
):
    store.register_workspace(WS)
    target = capture_entries(store, [(name, mode, data)])
    if name == b".git":
        (source / ".git").mkdir()
        (source / ".git" / "config").write_bytes(b"ordinary root metadata")
    result = preview(store, source, target)
    assert result.status == "blocked"
    assert paths(result)[(name,)].obstructions == (api().Obstruction[reason],)
    if name == b".git":
        assert paths(result)[(name,)].changes == (api().Change.OBSTRUCTION,)


@pytest.mark.parametrize(
    "case,code",
    [
        ("ignore", "IgnoreUnsupported"),
        ("reserved", "Scope"),
        ("special", "UnsupportedNative"),
        ("limit", Code.RESOURCE_LIMIT),
    ],
)
def test_live_refusal_is_complete_or_none(store, source, case, code):
    store.register_workspace(WS)
    target = save(store, source)
    kwargs = {}
    if case == "ignore":
        (source / ".yeokchamignore").write_bytes(b"*.tmp\n")
        (source / "ignored.tmp").write_bytes(b"not guessed")
    if case == "reserved":
        (source / ".yeokcham").mkdir()
    if case == "special":
        os.mkfifo(source / "pipe")
    if case == "limit":
        (source / "big").write_bytes(b"more than one byte")
        kwargs["limits"] = replace(ObservationLimits(), source_bytes=1)
    failure = refused(preview(store, source, target, **kwargs), code)
    assert failure.observation.code == code
    assert store.workspace(WS).cursor == target.capture


def test_retained_budget_refuses_before_native_scan(store, source):
    store.register_workspace(WS)
    (source / "file").write_bytes(b"retained")
    target = save(store, source)
    (source / ".yeokchamignore").write_bytes(b"*.tmp")
    failure = refused(
        preview(
            store, source, target, limits=replace(ObservationLimits(), object_bytes=1)
        ),
        Code.RESOURCE_LIMIT,
    )
    assert failure.observation is None


@pytest.mark.parametrize("race", ["root", "file", "membership"])
def test_actual_native_races_inherit_bounded_observation(
    store, source, monkeypatch, race
):
    store.register_workspace(WS)
    item = source / "f"
    item.write_bytes(b"old")
    target = save(store, source)
    old = os.open(item, os.O_WRONLY)

    def interfere():
        if race == "root":
            former = source.with_name("former")
            source.rename(former)
            source.mkdir()
            item.write_bytes(b"foreign")
        elif race == "file":
            os.pwrite(old, b"x", 0)
        else:
            (source / "surprise").write_bytes(b"external")

    try:
        observed.race_reader(monkeypatch, item, interfere, repeating=race == "file")
        value = preview(store, source, target)
        if race != "membership":
            failure = refused(value, "Unstable")
            assert failure.observation.path == (() if race == "root" else (b"f",))
        else:
            assert value.observation.attempts == 2
            assert paths(value)[(b"surprise",)].obstructions == (
                api().Obstruction.UNTRACKED,
            )
        assert store.workspace(WS).cursor == target.capture
    finally:
        os.close(old)


def test_hot_journal_preview_refuses_without_recovering_it(store, source):
    store.register_workspace(WS)
    target = save(store, source)
    expected = store.workspace(WS)
    db = store.path / "metadata.sqlite3"
    # Force a rollback journal spill in a disposable child, then exit before COMMIT.
    command = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], autocommit=True)
db.execute('PRAGMA cache_size=1')
db.execute('BEGIN IMMEDIATE')
db.execute('CREATE TABLE scratch_hot(b BLOB)')
for _ in range(30):
    db.execute('INSERT INTO scratch_hot VALUES(zeroblob(32768))')
os._exit(0)
"""
    subprocess.run([sys.executable, "-B", "-c", command, str(db)], check=True)
    journal = db.with_name("metadata.sqlite3-journal")
    old = journal.read_bytes()
    assert old[:8] == bytes.fromhex("d9d505f920a163d7")
    image = db.read_bytes()
    refused(preview(store, source, target, expected=expected), "RecoveryRequired")
    assert journal.read_bytes() == old and db.read_bytes() == image


def preview_worker(conn, store_path, source_root, target, expected, stall):
    with conn, PrivateStore.open(store_path, REPO) as store:
        real_read = os.read
        data_inode = (Path(source_root) / "f").stat().st_ino
        hit = False

        def pause(fd, count):
            nonlocal hit
            data = real_read(fd, count)
            if stall and data and not hit and os.fstat(fd).st_ino == data_inode:
                hit = True
                conn.send("reading")
                assert conn.poll(25) and conn.recv() == "continue"
            return data

        with patch("os.read", pause):
            conn.send(preview(store, source_root, target, expected=expected))


def test_independent_process_previews_and_final_cursor_revalidation(store, source):
    roots = [source / "a", source / "b"]
    workspaces = [WS, WorkspaceId(b"b" * 16)]
    cases = []
    procs = []
    context = multiprocessing.get_context("spawn")
    try:
        for root, workspace in zip(roots, workspaces, strict=True):
            root.mkdir()
            (root / "f").write_bytes(workspace.raw)
            store.register_workspace(workspace)
            target = save(store, root, workspace=workspace)
            cases.append((root, target, store.workspace(workspace)))
        for index, case in enumerate(cases):
            conn, child = context.Pipe()
            process = context.Process(
                target=preview_worker,
                args=(child, store.path, *case, index == 0),
            )
            process.start()
            child.close()
            procs.append((process, conn))
            assert conn.poll(20)
            value = conn.recv()
            if index == 0:
                assert value == "reading"
            else:
                assert paths(value)[(b"f",)].changes == (api().Change.UNCHANGED,)
        # Advance the first Space while its preview is stalled, without changing its source tree.
        snapshot, objects = persistence.closure(b"another saved State")
        store.append_capture(
            WS, snapshot, objects.get, expected=cases[0][2], key=b"advance"
        )
        procs[0][1].send("continue")
        assert procs[0][1].poll(20)
        refused(procs[0][1].recv(), "Stale")
        assert len(store.history(WS)) == 2 and len(store.history(workspaces[1])) == 1
    finally:
        manual.finish(procs)


names = st.binary(min_size=1, max_size=8).filter(
    lambda n: n not in (b".", b"..", b".git") and b"/" not in n and b"\0" not in n
)
leaves = st.dictionaries(names, st.binary(max_size=16), max_size=6)


@settings(max_examples=25, deadline=None)
@given(leaves, leaves)
def test_exact_diff_order_and_displacements(tmp_path_factory, target, live):
    # Native scan the generated trees to obtain verified canonical descriptors.
    mod = api()
    with TemporaryDirectory(dir=tmp_path_factory.getbasetemp()) as path:
        base = Path(path)
        maps = []
        for index, tree in enumerate([target, live]):
            folder = os.fsencode(base / str(index))
            os.mkdir(folder)
            for name, data in reversed(tuple(tree.items())):
                with open(folder + b"/" + name, "wb") as output:
                    output.write(data)
            maps.append(observed.read(folder)[2])
    desired, current = maps
    defects = {}
    ordered = mod._compare(desired, current, desired, defects)
    reversed_result = mod._compare(
        dict(reversed(tuple(desired.items()))),
        dict(reversed(tuple(current.items()))),
        desired,
        defects,
    )
    assert ordered == reversed_result
    expect = sorted((p,) for p in set(target) | set(live))
    assert [row.path for row in ordered] == expect
    for row in ordered:
        name = row.path[0]
        kind = mod.Change
        if name not in live:
            assert row.changes == (kind.CREATE,)
        elif name not in target:
            assert row.changes == (kind.REMOVE_FILE,)
            assert row.displaced is mod.Displaced.UNTRACKED
        elif live[name] != target[name]:
            assert row.changes == (kind.REPLACE_CONTENT,)
            assert row.displaced is mod.Displaced.UNCAPTURED
        else:
            assert row.changes == (kind.UNCHANGED,)
