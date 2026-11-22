"""Detached store contract, with SQL and content oracles independent of the adapter."""

import hashlib
import os
import re
import select
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from yeokcham import codec, content
from yeokcham.detached_store import DetachedStore, SpaceState
from yeokcham.errors import Code, ContentError
from yeokcham.identities import CaptureId, RepositoryId, SnapshotId, WorkspaceId
from yeokcham.object_files import StoreError
from yeokcham.private_store import PrivateStore

REPO = RepositoryId(b"r" * 32)
SPACE = WorkspaceId(b"w" * 16)
OTHER = WorkspaceId(b"b" * 16)
THIRD = WorkspaceId(b"c" * 16)


def objects(body):
    result = {}
    ident = content.write_content([body], result.__setitem__)
    data = content.encode_tree([content.File(b"f", content.Mode.REGULAR, ident)])
    tree = codec.object_id(data)
    result[tree] = data
    data = content.encode_snapshot(content.TreeId(tree.raw))
    snap = codec.object_id(data)
    result[snap] = data
    return SnapshotId(snap.raw), result


def record(store, body, key, workspace=SPACE):
    snap, payload = objects(body)
    return store.append_capture(
        workspace, snap, payload.get, expected=store.workspace(workspace), key=key
    )


def raw_db(path, mode="ro"):
    return sqlite3.connect(
        (path / "metadata.sqlite3").as_uri() + f"?mode={mode}&vfs=unix",
        uri=True,
        autocommit=True,
    )


def sql_oracle(path, state, closure, key=b"worker"):
    with closing(raw_db(path)) as c:
        assert c.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("PRAGMA application_id").fetchone() == (0x594B5031,)
        assert c.execute("PRAGMA user_version").fetchone() == (2,)
        assert c.execute("SELECT profile FROM repository").fetchone() == (
            "detached-pending-v1",
        )
        q = c.execute(
            "SELECT state,snapshot,digest,expected_version,parent,result_seq FROM save_request WHERE space=? AND key=?",
            (SPACE.raw, key),
        ).fetchone()
        roots = c.execute(
            "SELECT snapshot FROM root WHERE space=? AND key=?", (SPACE.raw, key)
        ).fetchall()
        count = c.execute(
            "SELECT count(*) FROM save WHERE space=?", (SPACE.raw,)
        ).fetchone()[0]
        position = c.execute(
            "SELECT version,cursor,next_seq FROM space WHERE id=?", (SPACE.raw,)
        ).fetchone()
    snap, expected = objects(b"worker")
    if state is None:
        assert q is None and not roots
    else:
        digest = hashlib.sha256(
            b"yeokcham/private-request/m1b1\0"
            + codec.encode([1, SPACE.raw, 0, None, snap.raw])
        ).digest()
        assert q == (
            state,
            snap.raw,
            digest,
            0,
            None,
            0 if state == "completed" else None,
        )
        assert roots == [(snap.raw,)]
    assert count == int(state == "completed")
    assert position == ((1, 0, 1) if count else (0, None, 0))
    if closure:
        for oid, data in expected.items():
            assert (path / "objects" / oid.hex()).read_bytes() == data


@pytest.fixture
def store(tmp_path):
    with DetachedStore.initialize(tmp_path / "store", REPO) as store:
        store.register_workspace(SPACE)
        yield store


def test_versions_and_read_only(store, tmp_path):
    with DetachedStore.open(store.path, REPO, read_only=True) as reader:
        assert reader.workspace(SPACE).cursor is None
        with pytest.raises(StoreError, match="read.only"):
            reader.register_workspace(OTHER)
    v1_path = tmp_path / "v1"
    with PrivateStore.initialize(v1_path, REPO):
        old = (v1_path / "metadata.sqlite3").read_bytes()
        with pytest.raises(StoreError):
            DetachedStore.open(v1_path, REPO)
        assert (v1_path / "metadata.sqlite3").read_bytes() == old
    with pytest.raises(StoreError):
        PrivateStore.open(store.path, REPO)
    with pytest.raises(StoreError):
        DetachedStore.open(store.path, RepositoryId(b"z" * 32))


def test_refuse_unknown_schema_existing_and_incomplete(store, tmp_path):
    incomplete = tmp_path / "incomplete"
    incomplete.mkdir()
    (incomplete / "keep").write_bytes(b"unchanged")
    with pytest.raises(StoreError):
        DetachedStore.initialize(incomplete, REPO)
    with pytest.raises(StoreError):
        DetachedStore.open(incomplete, REPO)
    assert list(incomplete.iterdir()) == [incomplete / "keep"]
    with closing(raw_db(store.path, "rw")) as c:
        c.execute("CREATE TABLE surprise(hidden INTEGER) STRICT")
    before = (store.path / "metadata.sqlite3").read_bytes()
    with pytest.raises(StoreError):
        DetachedStore.open(store.path, REPO)
    assert (store.path / "metadata.sqlite3").read_bytes() == before


def test_pending_stale_and_completed_replay(store):
    expected = store.workspace(SPACE)
    snap, payload = objects(b"worker")
    with pytest.raises(ContentError) as info:
        store.append_capture(
            SPACE, snap, lambda _: None, expected=expected, key=b"worker"
        )
    assert info.value.code is Code.UNAVAILABLE
    sql_oracle(store.path, "pending", False)
    with DetachedStore.open(store.path, REPO, read_only=True) as reader:
        request = reader.inspect_request(SPACE, b"worker")
        assert (
            request.state == "pending"
            and request.eligible
            and request.closure == "missing"
        )
        assert reader.inspect_roots(SPACE)[0][1] == request
    with pytest.raises(StoreError) as info:
        other, _ = objects(b"another")
        store.append_capture(
            SPACE, other, payload.get, expected=expected, key=b"worker"
        )
    assert info.value.code == "RequestMismatch"
    result = store.append_capture(
        SPACE, snap, payload.get, expected=expected, key=b"worker"
    )
    assert (
        store.append_capture(
            SPACE, snap, lambda _: None, expected=expected, key=b"worker"
        )
        == result
    )
    sql_oracle(store.path, "completed", True)
    pre = store.workspace(SPACE)
    changed, entries = objects(b"stale")
    with pytest.raises(ContentError):
        store.append_capture(SPACE, changed, lambda _: None, expected=pre, key=b"stale")
    record(store, b"new", b"new")
    with pytest.raises(StoreError) as info:
        store.append_capture(SPACE, changed, entries.get, expected=pre, key=b"stale")
    assert info.value.code == "Stale"
    pending = store.inspect_request(SPACE, b"stale")
    assert (
        pending.state == "pending"
        and not pending.eligible
        and pending.snapshot == changed
    )


def test_same_state_history_and_drafts(store):
    a = record(store, b"a", b"a")
    b = record(store, b"b", b"b")
    same = record(store, b"b", b"unchanged")
    assert not same.changed and same.capture == b.capture
    expected = store.workspace(SPACE)
    draft = store.create_draft(expected, a.capture, key=b"draft")
    wire = codec.encode(
        [9, 1, REPO.raw, SPACE.raw, 2, 1, 2, b.snapshot.raw, 0, a.snapshot.raw]
    )
    assert draft.wire == wire
    assert (
        draft.identity == hashlib.sha256(b"yeokcham/restore-draft/v1\0" + wire).digest()
    )
    assert draft.source.identity == b.capture and draft.target.identity == a.capture
    assert not draft.closed and not draft.stale
    with pytest.raises(StoreError) as info:
        store.create_draft(expected, b.capture, key=b"draft")
    assert info.value.code == "RequestMismatch"
    for target in (CaptureId(OTHER, 0), CaptureId(SPACE, 98)):
        with pytest.raises((StoreError, ContentError)):
            store.create_draft(expected, target, key=b"invalid")
    latest = record(store, b"a", b"again")
    assert latest.snapshot == a.snapshot and latest.capture != a.capture
    assert store.create_draft(expected, a.capture, key=b"draft").stale
    closed = store.close_draft(SPACE, b"draft")
    assert (
        closed.closed
        and closed.stale
        and store.inspect_draft(SPACE, b"draft") == closed
    )
    with DetachedStore.open(store.path, REPO, read_only=True) as reader:
        assert reader.inspect_draft(SPACE, b"draft") == closed
        assert len(reader.history(SPACE, after=0, limit=1)) == 1
        assert [c.parent for c in reader.history(SPACE)] == [None, a.capture, b.capture]
        assert len(reader.inspect_roots(SPACE)) == 4
        assert reader.read_snapshot(a.capture)
        assert reader.read_snapshot(b.capture)
    assert not hasattr(store, "restore") and not hasattr(store, "attach")


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_damaged_completed_closure_is_never_a_replayed_success(store, damage):
    snap, payload = objects(b"worker")
    expected = store.workspace(SPACE)
    store.append_capture(SPACE, snap, payload.get, expected=expected, key=b"worker")
    path = store.path / "objects" / snap.hex()
    path.unlink()
    if damage == "corrupt":
        path.write_bytes(b"garbage")
    request = store.inspect_request(SPACE, b"worker")
    assert request.state == "completed" and request.closure == (
        "missing" if damage == "missing" else "invalid"
    )
    with pytest.raises(ContentError) as info:
        store.append_capture(SPACE, snap, payload.get, expected=expected, key=b"worker")
    assert info.value.code is (
        Code.UNAVAILABLE if damage == "missing" else Code.INTEGRITY
    )
    with pytest.raises(ContentError):
        store.create_draft(store.workspace(SPACE), CaptureId(SPACE, 0), key=b"draft")


def test_sql_rejects_direct_tampering(store):
    record(store, b"a", b"a")
    with closing(raw_db(store.path, "rw")) as c:
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA recursive_triggers=ON")
        for statement in (
            "DELETE FROM root",
            "UPDATE root SET snapshot=zeroblob(32)",
            "DELETE FROM save",
            "UPDATE save SET snapshot=zeroblob(32)",
            "UPDATE space SET version=version+1",
            "UPDATE save_request SET state='pending'",
            "DELETE FROM save_request",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                c.execute(statement)


def test_read_only_sidecar_refusal(store):
    sidecar = store.path / "metadata.sqlite3-journal"
    sidecar.write_bytes(b"untouched")
    with pytest.raises(StoreError) as info:
        DetachedStore.open(store.path, REPO, read_only=True)
    assert info.value.code == "RecoveryRequired"
    assert sidecar.read_bytes() == b"untouched"


def test_writer_reopen_seals_exact_marker_but_inspector_never_syncs(store, monkeypatch):
    calls = []
    real_fsync = os.fsync
    marker = (store.path / "FORMAT").stat()

    def inspect_sync(fd):
        inode = os.fstat(fd)
        calls.append((inode.st_dev, inode.st_ino))
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", inspect_sync)
    with DetachedStore.open(store.path, REPO, read_only=True):
        assert calls == []
    with DetachedStore.open(store.path, REPO):
        assert (marker.st_dev, marker.st_ino) in calls


def process(path, phase, *, preload=None):
    env = None if preload is None else {**os.environ, "LD_PRELOAD": str(preload)}
    return subprocess.Popen(
        [sys.executable, "-B", __file__, "child", str(path), phase],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )


def run_worker(path, phase):
    with DetachedStore.open(path, REPO) as store:
        if phase == "pause":

            def hook(event):
                if event == "temp-written":
                    print("ready", flush=True)
                    sys.stdin.readline()

            store.fault = hook
        elif phase in ("kill-sync", "ioerr-sync", "full-write"):

            def arm(event):
                if event == "completion-before-commit":
                    suffix = "" if phase == "full-write" else "-journal"
                    os.environ["M1B1_FAULT_FILE"] = (
                        str(path / "metadata.sqlite3") + suffix
                    )
                    os.environ["M1B1_FAULT_MODE"] = phase

            store.fault = arm
        elif phase != "none":
            store.fault = lambda event: os._exit(73) if event == phase else None
        if phase.startswith("draft-"):
            store.create_draft(
                store.workspace(SPACE), CaptureId(SPACE, 0), key=b"draft"
            )
            return
        if phase.startswith("close-draft-"):
            store.close_draft(SPACE, b"draft")
            return
        snap, payload = objects(b"worker")
        try:
            store.append_capture(
                SPACE,
                snap,
                payload.get,
                expected=SpaceState(SPACE, 0, None, 0),
                key=b"worker",
            )
        except StoreError as error:
            if phase not in ("ioerr-sync", "full-write"):
                raise
            assert error.code == "UncertainCommit"
            assert error.__cause__.sqlite_errorcode & 255 == (
                sqlite3.SQLITE_IOERR if phase == "ioerr-sync" else sqlite3.SQLITE_FULL
            )
            sys.exit(74)


@pytest.mark.parametrize(
    ("phase", "state", "closure"),
    [
        ("pending-before-commit", None, False),
        ("pending-committed", "pending", False),
        ("temp-written", "pending", False),
        ("file-synced", "pending", False),
        ("object-linked", "pending", False),
        ("object-dir-synced", "pending", False),
        ("objects-durable", "pending", True),
        ("completion-before-commit", "pending", True),
        ("completion-committed", "completed", True),
    ],
)
def test_process_interruption_and_exact_retry(store, phase, state, closure):
    with process(store.path, phase) as p:
        stdout, stderr = p.communicate(timeout=15)
        assert p.returncode == 73, (stdout, stderr)
    with DetachedStore.open(store.path, REPO) as reopened:
        sql_oracle(store.path, state, closure)
        snap, payload = objects(b"worker")
        retry = reopened.append_capture(
            SPACE,
            snap,
            payload.get,
            expected=SpaceState(SPACE, 0, None, 0),
            key=b"worker",
        )
        assert retry.capture == CaptureId(SPACE, 0)
        sql_oracle(store.path, "completed", True)


def test_independent_spaces_and_duplicate_processes(store):
    store.register_workspace(OTHER)
    store.register_workspace(THIRD)
    record(store, b"before", b"before", THIRD)
    with process(store.path, "pause") as holding:
        try:
            assert select.select([holding.stdout], [], [], 10)[0]
            assert holding.stdout.readline() == b"ready\n"
            assert record(store, b"other", b"other", OTHER).capture == CaptureId(
                OTHER, 0
            )
            with DetachedStore.open(store.path, REPO, read_only=True) as reader:
                assert reader.history(THIRD)[0].identity == CaptureId(THIRD, 0)
                assert reader.inspect_request(SPACE, b"worker").state == "pending"
        finally:
            holding.kill()
            holding.communicate(timeout=10)
    with process(store.path, "none") as a, process(store.path, "none") as b:
        for child in (a, b):
            _, err = child.communicate(timeout=15)
            assert child.returncode == 0, err
    sql_oracle(store.path, "completed", True)


@pytest.fixture(scope="module")
def commit_fault_library(tmp_path_factory):
    scratch = tmp_path_factory.mktemp("commit-fault")
    report = (
        Path(__file__).resolve().parents[2] / "docs/v2/implementation/M1B1_REPORT.md"
    )
    match = re.search(
        r"### `commit_fault\.c`\s+```c\n(.*?)\n```", report.read_text(), re.DOTALL
    )
    assert match is not None
    source, binary = scratch / "fault.c", scratch / "fault.so"
    source.write_text(match[1] + "\n")
    subprocess.run(
        [
            "cc",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-shared",
            "-fPIC",
            source,
            "-ldl",
            "-o",
            binary,
        ],
        check=True,
        timeout=30,
    )
    return binary


@pytest.mark.parametrize(
    ("phase", "exit_code"), [("kill-sync", -9), ("ioerr-sync", 74), ("full-write", 74)]
)
def test_real_sqlite_completion_faults(store, commit_fault_library, phase, exit_code):
    with process(store.path, phase, preload=commit_fault_library) as child:
        _, stderr = child.communicate(timeout=15)
        assert child.returncode == exit_code, stderr
        assert b"injected" in stderr
    with DetachedStore.open(store.path, REPO) as recovered:
        sql_oracle(store.path, "pending", True)
        result = record(recovered, b"worker", b"worker")
        assert result.capture == CaptureId(SPACE, 0)
        sql_oracle(store.path, "completed", True)


@pytest.mark.parametrize(
    ("phase", "rows", "closures"),
    [
        ("draft-before-commit", 0, 0),
        ("draft-committed", 1, 0),
        ("close-draft-before-commit", 1, 0),
        ("close-draft-committed", 1, 1),
    ],
)
def test_draft_process_exit_preserves_roots(store, phase, rows, closures):
    first = record(store, b"a", b"a")
    record(store, b"b", b"b")
    before = store.workspace(SPACE)
    if phase.startswith("close-draft"):
        store.create_draft(before, first.capture, key=b"draft")
    with process(store.path, phase) as child:
        _, stderr = child.communicate(timeout=15)
        assert child.returncode == 73, stderr
    with DetachedStore.open(store.path, REPO) as recovered:
        with closing(raw_db(store.path)) as c:
            assert c.execute("PRAGMA foreign_key_check").fetchall() == []
            assert c.execute("SELECT count(*) FROM restore_draft").fetchone() == (rows,)
            assert c.execute("SELECT count(*) FROM draft_close").fetchone() == (
                closures,
            )
            assert c.execute("SELECT count(*) FROM root").fetchone() == (2,)
        assert recovered.workspace(SPACE) == before
        assert recovered.read_snapshot(first.capture)
        if rows:
            assert recovered.inspect_draft(SPACE, b"draft").closed == bool(closures)


@given(st.lists(st.binary(min_size=1, max_size=8), min_size=1, max_size=4))
@settings(max_examples=8, deadline=None)
def test_save_digest_identity_and_unchanged_property(tmp_path_factory, bodies):
    with (
        tempfile.TemporaryDirectory(dir=tmp_path_factory.getbasetemp()) as d,
        DetachedStore.initialize(Path(d) / "store", REPO) as store,
    ):
        store.register_workspace(SPACE)
        expected = []
        for i, body in enumerate(bodies):
            outcome = record(store, body, str(i).encode())
            if not expected or expected[-1] != body:
                expected.append(body)
            assert outcome.capture.sequence == len(expected) - 1
        assert [e.snapshot for e in store.history(SPACE)] == [
            objects(b)[0] for b in expected
        ]


if __name__ == "__main__":
    run_worker(Path(sys.argv[2]), sys.argv[3])
