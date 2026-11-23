"""Qualify durable copy-out results and atomic completed retention ownership."""

import errno
import json
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager

import pytest
import test_copy_out_applying_store as applying
import test_copy_out_materialized_store as materialized
import test_copy_out_prepared_store as prepared
import test_copy_out_stage_store as stages
import test_restore_plan_store as saves
from yeokcham.copy_out_completed_store import (
    CompletedCopyOut,
    CopyOutCompletedReader,
    CopyOutCompletedStore,
    PausedCopyOutCompletion,
    PausedCopyOutResult,
)
from yeokcham.copy_out_materialized_store import CopyOutMaterializedReader
from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.copy_out_publish_native import CopyOutPublisher
from yeokcham.errors import ContentError
from yeokcham.object_files import StoreError

REPO, SPACE, KEY = stages.REPO, stages.SPACE, stages.KEY
probe = stages.probe


@contextmanager
def ready(root, kind="small", *, store_type=CopyOutCompletedStore):
    with materialized.published(root, kind, store_type=store_type) as data:
        store, path, live, dest, target, recorded, staged, publication = data
        proof = materialized.materialize(store, recorded)
        yield store, path, live, dest, target, recorded, staged, publication, proof


@pytest.fixture
def source(tmp_path):
    with ready(tmp_path) as data:
        yield data


def commit(store, recorded, key=KEY):
    return store.commit_copy_out(SPACE, key=key, plan=recorded.identity)


def complete(store, recorded, key=KEY):
    return store.complete_copy_out(SPACE, key=key, plan=recorded.identity)


def sql_state(path):
    result = materialized.sql_state(path)
    with closing(saves.connect(path)) as db:
        for table in (
            "copy_out_result",
            "copy_out_result_pause",
            "copy_out_completed",
            "copy_out_completion_pause",
        ):
            result[table] = db.execute(f"SELECT * FROM {table}").fetchall()
    return result


def pins(path, recorded):
    with closing(saves.connect(path)) as db:
        return {
            table: db.execute(
                f"SELECT * FROM {table} WHERE plan=?", (recorded.identity.raw,)
            ).fetchall()
            for table in (
                "copy_out_plan_pin",
                "copy_out_prepared_pin",
                "copy_out_applying_pin",
                "copy_out_materialized_pin",
                "copy_out_pending_pin",
                "copy_out_completed_pin",
                "copy_out_root_pin",
                "copy_out_completed_attempt",
            )
        }


def assert_owner(path, recorded, staged, *, completed):
    rows = pins(path, recorded)
    expected = (
        staged.claim.operation.raw,
        recorded.identity.raw,
        SPACE.raw,
        recorded.key,
        recorded.plan.target_state.raw,
    )
    assert rows["copy_out_root_pin"] == [
        (
            "completed" if completed else "pending",
            staged.claim.operation.raw if completed else recorded.identity.raw,
            *expected,
        )
    ]
    for table in (
        "copy_out_plan_pin",
        "copy_out_prepared_pin",
        "copy_out_applying_pin",
        "copy_out_materialized_pin",
        "copy_out_pending_pin",
    ):
        assert bool(rows[table]) is (not completed)
    assert rows["copy_out_completed_pin"] == ([expected] if completed else [])
    assert rows["copy_out_completed_attempt"] == (
        [(staged.claim.operation.raw, recorded.identity.raw, staged.claim.token.raw, 1)]
        if completed
        else []
    )
    with closing(saves.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def no_output_scan(monkeypatch):
    materialized.no_installation(monkeypatch)

    def refuse(*args, **kwargs):
        pytest.fail("result or retention scanned today's output contents")

    monkeypatch.setattr(CopyOutPublisher, "verify", refuse)
    monkeypatch.setattr(CopyOutPublisher, "verify_installed", refuse)
    monkeypatch.setattr(CopyOutPublisher, "_bound", refuse)


@pytest.mark.parametrize("kind", ("rich", "empty"))
def test_result_then_completed_transfer_keeps_exact_history_and_physical_files(
    tmp_path, probe, monkeypatch, kind
):
    with ready(tmp_path, kind) as data:
        store, path, live, dest, target, recorded, staged, _, proof = data
        no_output_scan(monkeypatch)
        native = prepared.identities(dest)
        current = store.workspace(SPACE)
        before = sql_state(path)
        assert_owner(path, recorded, staged, completed=False)
        result = commit(store, recorded)
        assert result.materialized == proof
        assert (
            result.target == recorded.plan.target
            and result.destination == recorded.plan.destination
        )
        assert_owner(path, recorded, staged, completed=False)
        with CopyOutCompletedReader.open(path, REPO) as reader:
            assert reader.inspect_copy_out_result(SPACE, KEY) == result
            assert reader.inspect_copy_out_completed(SPACE, KEY) is None
        done = complete(store, recorded)
        assert done == CompletedCopyOut(result) and done.label == "Done"
        assert_owner(path, recorded, staged, completed=True)
        assert prepared.identities(dest) == native
        assert stages.inventory(dest) == stages.inventory(target)
        assert stages.locator(dest).read_bytes() == staged.claim.encode()
        prepared.check_native(dest, staged.binding.root, probe[2])
        assert (live / "f").read_bytes() == b"later live work"
        assert store.workspace(SPACE) == current
        after = sql_state(path)
        for table in before.keys() - {"copy_out_result", "copy_out_completed"}:
            assert after[table] == before[table]
        assert after["copy_out_result"] == [(recorded.identity.raw, proof.evidence)]
        assert after["copy_out_completed"] == [
            (
                recorded.identity.raw,
                proof.evidence,
                staged.claim.operation.raw,
                staged.claim.token.raw,
                proof.state.raw,
            )
        ]
        with CopyOutCompletedReader.open(path, REPO) as reader:
            assert reader.inspect_copy_out_result(SPACE, KEY) == result
            assert reader.inspect_copy_out_completed(SPACE, KEY) == done
            assert reader.inspect_copy_out_materialized(SPACE, KEY) == proof
            assert reader.inspect_copy_out_result(SPACE, b"absent") is None
            assert reader.inspect_copy_out_completed(SPACE, b"absent") is None
            assert bool(reader.read_snapshot(recorded.plan.target)) is (kind != "empty")


def test_result_requires_materialized_and_completion_requires_result(tmp_path):
    with materialized.published(tmp_path, store_type=CopyOutCompletedStore) as data:
        store, path, _, _, _, recorded, _, _ = data
        with pytest.raises(ContentError, match="needs Materialized"):
            commit(store, recorded)
        with pytest.raises(ContentError, match="needs a durable result"):
            complete(store, recorded)
        proof = materialized.materialize(store, recorded)
        with pytest.raises(ContentError, match="needs a durable result"):
            complete(store, recorded)
        for method in (store.commit_copy_out, store.complete_copy_out):
            with pytest.raises(ContentError, match="original key"):
                method(SPACE, key=b"wrong", plan=recorded.identity)
            with pytest.raises(StoreError, match="RequestMismatch"):
                method(SPACE, key=KEY, plan=CopyOutPlanId(b"x" * 32))
            with pytest.raises(TypeError, match="exact CopyOutPlanId"):
                method(SPACE, key=KEY, plan=recorded.identity.raw)
        assert sql_state(path)["copy_out_result"] == []
        assert commit(store, recorded).materialized == proof


def test_materialization_pause_does_not_admit_a_result(tmp_path):
    with materialized.published(tmp_path, store_type=CopyOutCompletedStore) as data:
        store, path, _, dest, _, recorded, _, _ = data
        (dest / "f").write_bytes(b"later output")
        with pytest.raises(StoreError, match="RecoveryRequired"):
            materialized.materialize(store, recorded)
        with pytest.raises(StoreError, match="materialization is paused"):
            commit(store, recorded)
        assert sql_state(path)["copy_out_result"] == []


@pytest.mark.parametrize(
    "change",
    (
        "bytes",
        "missing",
        "replaced-root",
        "rebound-parent",
        "locator-child",
        "marker-bytes",
        "replaced-marker",
        "stage-slot",
        "root-git",
    ),
)
@pytest.mark.parametrize("phase", ("result", "completion"))
def test_later_work_preserved_and_first_result_still_requires_bound_placement(
    source, monkeypatch, change, phase
):
    store, path, live, dest, _, recorded, staged, _, _ = source
    later = saves.save(store, b"later independent source", b"source after Materialized")
    current = store.workspace(SPACE)
    live.rename(live.with_name("later source location"))
    result = commit(store, recorded) if phase == "completion" else None
    held = path.parent / "held"
    if change == "bytes":
        (dest / "f").write_bytes(b"later output bytes")
    elif change == "missing":
        dest.rename(held)
    elif change == "replaced-root":
        dest.rename(held)
        dest.mkdir()
        (dest / "foreign").write_bytes(b"keep replacement root")
    elif change == "rebound-parent":
        dest.parent.rename(held)
        dest.parent.mkdir()
        dest.mkdir()
        (dest / "foreign").write_bytes(b"keep replacement parent")
    elif change == "locator-child":
        (stages.locator(dest).parent / "later child").write_bytes(
            b"keep unexpected metadata"
        )
    elif change == "marker-bytes":
        marker = stages.locator(dest)
        marker.chmod(0o600)
        marker.write_bytes(b"later claim bytes")
        marker.chmod(0o400)
    elif change == "replaced-marker":
        marker = stages.locator(dest)
        marker.rename(marker.with_name("original claim"))
        marker.write_bytes(staged.claim.encode())
        marker.chmod(0o400)
    elif change == "stage-slot":
        held = path / "staging" / "copy-out" / staged.claim.token.hex()
        held.mkdir()
        (held / "foreign").write_bytes(b"keep reappeared slot")
    else:
        (dest / ".git").mkdir()
        (dest / ".git" / "later").write_bytes(b"later git data")
    roots = [root for root in (dest, held) if root.is_dir()]
    data = [stages.inventory(root) for root in roots]
    controls = [
        (root / ".yeokcham-v2", stages.inventory(root / ".yeokcham-v2"))
        for root in roots
        if (root / ".yeokcham-v2").is_dir()
    ]
    native = [prepared.identities(root) for root in roots]
    no_output_scan(monkeypatch)
    paused = phase == "result" and change in (
        "missing",
        "replaced-root",
        "rebound-parent",
        "marker-bytes",
        "replaced-marker",
        "stage-slot",
    )
    if paused:
        with pytest.raises(StoreError, match="RecoveryRequired"):
            commit(store, recorded)
        with pytest.raises(StoreError, match="explicit Recovery"):
            commit(store, recorded)
        with CopyOutCompletedReader.open(path, REPO) as reader:
            assert isinstance(
                reader.inspect_copy_out_result(SPACE, KEY), PausedCopyOutResult
            )
        assert sql_state(path)["copy_out_result"] == []
    else:
        if phase == "completion":

            def refuse_placement(*args, **kwargs):
                pytest.fail(
                    "durable result replay or completion checked output placement"
                )

            monkeypatch.setattr(CopyOutPublisher, "verify_placement", refuse_placement)
        result = commit(store, recorded)
        done = complete(store, recorded)
        assert done.result == result
        assert commit(store, recorded) == result and complete(store, recorded) == done
    assert [stages.inventory(root) for root in roots] == data
    assert all(stages.inventory(root) == content for root, content in controls)
    assert [prepared.identities(root) for root in roots] == native
    assert store.workspace(SPACE) == current and current.cursor == later.capture
    assert_owner(path, recorded, staged, completed=not paused)


@pytest.mark.parametrize("phase", ("result", "completion"))
@pytest.mark.parametrize("damage", ("missing", "corrupt"))
def test_unavailable_retained_inputs_pause_without_transferring_ownership(
    source, phase, damage
):
    store, path, _, dest, _, recorded, staged, _, proof = source
    result = commit(store, recorded) if phase == "completion" else None
    member = path / "objects" / proof.state.hex()
    held = path.parent / "retained original State"
    member.rename(held)
    if damage == "corrupt":
        member.write_bytes(b"invalid retained object")
        member.chmod(0o600)
    native = prepared.identities(dest)
    method = commit if phase == "result" else complete
    with pytest.raises(StoreError, match="RecoveryRequired"):
        method(store, recorded)
    assert prepared.identities(dest) == native
    assert_owner(path, recorded, staged, completed=False)
    if damage == "corrupt":
        member.rename(path.parent / "retained damaged object")
    held.rename(member)
    with pytest.raises(StoreError, match="explicit Recovery"):
        method(store, recorded)
    with CopyOutCompletedReader.open(path, REPO) as reader:
        if phase == "result":
            assert reader.inspect_copy_out_result(SPACE, KEY) == PausedCopyOutResult(
                proof
            )
            assert reader.inspect_copy_out_completed(SPACE, KEY) is None
        else:
            assert reader.inspect_copy_out_result(SPACE, KEY) == result
            assert reader.inspect_copy_out_completed(
                SPACE, KEY
            ) == PausedCopyOutCompletion(result)
    pause = (
        "copy_out_result_pause" if phase == "result" else "copy_out_completion_pause"
    )
    with closing(saves.connect(path)) as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(f"UPDATE {pause} SET materialized=materialized")
        with pytest.raises(sqlite3.IntegrityError, match="retained"):
            db.execute(f"DELETE FROM {pause}")
        if phase == "result":
            with pytest.raises(sqlite3.IntegrityError, match="unpaused Materialized"):
                db.execute(
                    "INSERT INTO copy_out_result VALUES(?,?)",
                    (recorded.identity.raw, proof.evidence),
                )
        else:
            with pytest.raises(sqlite3.IntegrityError, match="pending root"):
                db.execute(
                    "INSERT INTO copy_out_completed VALUES(?,?,?,?,?)",
                    (
                        recorded.identity.raw,
                        proof.evidence,
                        staged.claim.operation.raw,
                        staged.claim.token.raw,
                        proof.state.raw,
                    ),
                )


def test_terminal_replay_is_historical_even_if_output_and_retained_content_are_unavailable(
    source, monkeypatch
):
    store, path, _, dest, _, recorded, staged, _, proof = source
    result = commit(store, recorded)
    done = complete(store, recorded)
    dest.rename(dest.with_name("later location"))
    member = path / "objects" / proof.state.hex()
    member.rename(path.parent / "held State")
    no_output_scan(monkeypatch)
    with CopyOutCompletedStore.open(path, REPO) as reopened:
        assert commit(reopened, recorded) == result
        assert complete(reopened, recorded) == done
    with CopyOutCompletedReader.open(path, REPO) as reader:
        assert reader.inspect_copy_out_result(SPACE, KEY) == result
        assert reader.inspect_copy_out_completed(SPACE, KEY) == done
        with pytest.raises(ContentError):
            reader.read_snapshot(recorded.plan.target)
    assert_owner(path, recorded, staged, completed=True)


@pytest.mark.parametrize("when", ("before-verification", "after-verification"))
def test_current_attachment_exclusions_are_rechecked_before_first_result(source, when):
    store, path, _, dest, target, recorded, staged, _, proof = source
    other = path.parent / "other Space"
    other.mkdir(mode=0o700)
    current = store.workspace(SPACE)
    native = prepared.identities(dest)

    def change_scope():
        child = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                materialized._ATTACH_OTHER.replace(
                    "CopyOutMaterializedStore", "CopyOutCompletedStore"
                ).replace("copy_out_materialized_store", "copy_out_completed_store"),
                str(path),
                str(other),
                str(dest.parent),
            ],
            capture_output=True,
            check=False,
            timeout=30,
        )
        assert child.returncode == 0, child.stderr

    if when == "before-verification":
        change_scope()
    else:

        def event(name):
            if name == "copy-out-result-placement-verified":
                change_scope()

        store._metadata.fault = event
    with pytest.raises(StoreError, match="RecoveryRequired"):
        commit(store, recorded)
    store._metadata.fault = None
    assert (other / "work" / ".yeokcham-v2" / "attachment.cbor").is_file()
    assert stages.inventory(dest) == stages.inventory(target)
    assert prepared.identities(dest) == native
    assert store.workspace(SPACE) == current
    assert sql_state(path)["copy_out_result"] == []
    assert sql_state(path)["copy_out_result_pause"] == [
        (recorded.identity.raw, proof.evidence)
    ]
    assert_owner(path, recorded, staged, completed=False)


_WORKER = """
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
from yeokcham import _observation_linux as linux
from yeokcham.copy_out_completed_store import CopyOutCompletedStore
from yeokcham.copy_out_plan import CopyOutPlanId
from yeokcham.copy_out_publish_native import CopyOutPublisher
from yeokcham.copy_out_stage_native import PrivateCopyOutStage
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.object_files import StoreError

path=Path(sys.argv[1])
method,cut=sys.argv[3:]
mode=os.environ.get('YC_SQL_FAULT')
def no_output(*args,**kwargs):
    raise AssertionError('result/retention touched or rebuilt output')
for name in ('publish','verify','verify_installed','_bound'):
    setattr(CopyOutPublisher,name,no_output)
PrivateCopyOutStage.build=no_output
linux._LIBC.renameat2=no_output
with CopyOutCompletedStore.open(path,RepositoryId(b'r'*32),timeout=5) as store:
    def stop(event):
        if event!=cut:
            return
        if mode is None:
            os.kill(os.getpid(),signal.SIGKILL)
        suffix='' if mode=='full-write' else '-journal'
        os.environ['M1B1_FAULT_FILE']=str(path/('metadata.sqlite3'+suffix))
        os.environ['M1B1_FAULT_MODE']=mode
    store._metadata.fault=stop
    args=dict(key=b'original copy-out',plan=CopyOutPlanId.from_hex(sys.argv[2]))
    try:
        if method in ('result','finish'):
            result=store.commit_copy_out(WorkspaceId(b'w'*16),**args)
        if method in ('completion','finish'):
            done=store.complete_copy_out(WorkspaceId(b'w'*16),**args)
            result=done.result
    except StoreError as error:
        if mode not in ('ioerr-sync','full-write'):
            raise
        assert error.code=='UncertainCommit',error
        expected=sqlite3.SQLITE_FULL if mode=='full-write' else sqlite3.SQLITE_IOERR
        assert error.__cause__.sqlite_errorcode & 255 == expected
        sys.exit(74)
    print(json.dumps([result.target.sequence,result.materialized.state.hex(),result.destination.hex(),
                      result.materialized.evidence.hex()]),flush=True)
"""


def command(path, recorded, method, cut="none"):
    return [
        sys.executable,
        "-B",
        "-c",
        _WORKER,
        str(path),
        recorded.identity.hex(),
        method,
        cut,
    ]


_CUTS = (
    ("result", "copy-out-result-placement-verified", None, False, False),
    ("result", "copy-out-result-inputs-verified", None, False, False),
    ("result", "copy-out-result-before-commit", None, False, False),
    ("result", "copy-out-result-before-commit", "kill-sync", False, False),
    ("result", "copy-out-result-committed", None, True, False),
    ("completion", "copy-out-completion-inputs-verified", None, True, False),
    ("completion", "copy-out-completed-before-commit", None, True, False),
    ("completion", "copy-out-completed-before-commit", "kill-sync", True, False),
    ("completion", "copy-out-completed-committed", None, True, True),
)


@pytest.mark.parametrize("method,cut,mode,result_committed,retention_committed", _CUTS)
def test_process_death_preserves_one_root_owner_and_original_key_result(
    source, tmp_path, probe, method, cut, mode, result_committed, retention_committed
):
    store, path, live, dest, target, recorded, staged, _, proof = source
    if method == "completion":
        commit(store, recorded)
    before = sql_state(path)
    native = prepared.identities(dest)
    child = subprocess.run(
        command(path, recorded, method, cut),
        capture_output=True,
        check=False,
        timeout=30,
        env=applying.fault_environment(tmp_path, probe, mode) if mode else None,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    if mode:
        assert b"SIGKILL at SQLite sync" in child.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            CopyOutCompletedReader.open(path, REPO)
    with CopyOutCompletedStore.open(path, REPO):
        state = sql_state(path)
    assert bool(state["copy_out_result"]) is result_committed
    assert bool(state["copy_out_completed"]) is retention_committed
    for table in before.keys() - {"copy_out_result", "copy_out_completed"}:
        assert state[table] == before[table]
    assert_owner(path, recorded, staged, completed=retention_committed)
    assert prepared.identities(dest) == native and stages.inventory(
        dest
    ) == stages.inventory(target)
    assert stages.locator(dest).read_bytes() == staged.claim.encode()
    assert (live / "f").read_bytes() == b"later live work"
    retry = command(path, recorded, "finish")
    with (
        subprocess.Popen(
            retry, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as first,
        subprocess.Popen(
            retry, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as second,
    ):
        outputs = [worker.communicate(timeout=30) for worker in (first, second)]
        assert first.returncode == second.returncode == 0, outputs
    result = commit(store, recorded)
    done = complete(store, recorded)
    expected = [
        result.target.sequence,
        proof.state.hex(),
        result.destination.hex(),
        proof.evidence.hex(),
    ]
    assert all(json.loads(out) == expected for out, _ in outputs)
    assert done.result == result
    assert_owner(path, recorded, staged, completed=True)
    assert prepared.identities(dest) == native


@pytest.mark.parametrize(
    "phase,transaction",
    (("result", "copy-out-result"), ("completion", "copy-out-completed")),
)
@pytest.mark.parametrize("mode", ("ioerr-sync", "full-write"))
def test_sqlite_commit_failure_keeps_previous_result_and_pending_pins(
    source, tmp_path, probe, phase, transaction, mode
):
    store, path, _, dest, _, recorded, staged, _, _ = source
    if phase == "completion":
        commit(store, recorded)
    before = sql_state(path)
    native = prepared.identities(dest)
    child = subprocess.run(
        command(path, recorded, phase, transaction + "-before-commit"),
        capture_output=True,
        check=False,
        timeout=30,
        env=applying.fault_environment(tmp_path, probe, mode),
    )
    assert child.returncode == 74, child.stderr
    with CopyOutCompletedStore.open(path, REPO):
        assert sql_state(path) == before
    assert_owner(path, recorded, staged, completed=False)
    assert prepared.identities(dest) == native
    commit(store, recorded)
    complete(store, recorded)
    assert_owner(path, recorded, staged, completed=True)


@pytest.mark.parametrize(
    "phase,transaction",
    (("result", "copy-out-result-pause"), ("completion", "copy-out-completion-pause")),
)
@pytest.mark.parametrize(
    "cut,mode,committed",
    (
        ("-before-commit", None, False),
        ("-before-commit", "kill-sync", False),
        ("-committed", None, True),
    ),
)
def test_pause_interruption_retains_the_exact_inputs_and_owner(
    source, tmp_path, probe, phase, transaction, cut, mode, committed
):
    store, path, _, dest, _, recorded, staged, _, proof = source
    if phase == "completion":
        commit(store, recorded)
    member = path / "objects" / proof.state.hex()
    member.rename(path.parent / "held State")
    child = subprocess.run(
        command(path, recorded, phase, transaction + cut),
        capture_output=True,
        check=False,
        timeout=30,
        env=applying.fault_environment(tmp_path, probe, mode) if mode else None,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    if mode:
        assert b"SIGKILL at SQLite sync" in child.stderr
        with pytest.raises(StoreError, match="RecoveryRequired"):
            CopyOutCompletedReader.open(path, REPO)
    table = (
        "copy_out_result_pause" if phase == "result" else "copy_out_completion_pause"
    )
    with CopyOutCompletedStore.open(path, REPO):
        assert bool(sql_state(path)[table]) is committed
    with pytest.raises(StoreError, match="RecoveryRequired"):
        (commit if phase == "result" else complete)(store, recorded)
    assert sql_state(path)[table] == [(recorded.identity.raw, proof.evidence)]
    assert_owner(path, recorded, staged, completed=False)
    assert stages.locator(dest).read_bytes() == staged.claim.encode()


@pytest.mark.parametrize(
    "phase,transaction",
    (("result", "copy-out-result-pause"), ("completion", "copy-out-completion-pause")),
)
@pytest.mark.parametrize("mode", ("ioerr-sync", "full-write"))
def test_pause_write_failure_reports_uncertainty_and_does_not_transfer_roots(
    source, tmp_path, probe, phase, transaction, mode
):
    store, path, _, _, _, recorded, staged, _, proof = source
    if phase == "completion":
        commit(store, recorded)
    (path / "objects" / proof.state.hex()).rename(path.parent / "held State")
    before = sql_state(path)
    child = subprocess.run(
        command(path, recorded, phase, transaction + "-before-commit"),
        capture_output=True,
        check=False,
        timeout=30,
        env=applying.fault_environment(tmp_path, probe, mode),
    )
    assert child.returncode == 74, child.stderr
    with CopyOutCompletedStore.open(path, REPO):
        assert sql_state(path) == before
    assert_owner(path, recorded, staged, completed=False)


def test_independent_reader_sees_pending_then_completed_ownership_at_commit(source):
    store, path, _, _, _, recorded, staged, _, _ = source
    commit(store, recorded)
    observed = []
    with closing(saves.connect(path)) as outside:

        def event(name):
            if name == "copy-out-completed-before-commit":
                observed.extend(
                    outside.execute(
                        "SELECT owner_kind,root FROM copy_out_root_pin WHERE plan=?",
                        (recorded.identity.raw,),
                    ).fetchall()
                )

        store._metadata.fault = event
        complete(store, recorded)
        store._metadata.fault = None
        assert outside.execute(
            "SELECT owner_kind,root FROM copy_out_root_pin WHERE plan=?",
            (recorded.identity.raw,),
        ).fetchall() == [("completed", recorded.plan.target_state.raw)]
    assert observed == [("pending", recorded.plan.target_state.raw)]
    assert_owner(path, recorded, staged, completed=True)


def test_recorded_unsealed_attempts_remain_retained_at_completed(tmp_path):
    with stages.planned(tmp_path, store_type=CopyOutCompletedStore) as data:
        store, path, _, _, _, recorded = data

        def stop(event):
            if event == "copy-out-stage-entry-written":
                raise OSError(errno.EIO, "interrupted private attempt")

        store._metadata.fault = stop
        with pytest.raises(StoreError):
            stages.stage(store, recorded)
        store._metadata.fault = None
        with closing(saves.connect(path)) as db:
            old_token = db.execute(
                "SELECT token FROM copy_out_stage_attempt"
            ).fetchone()[0]
        old = path / "staging" / "copy-out" / old_token.hex()
        (old / "later work").write_bytes(b"retain uncertain private work")
        native = prepared.identities(old)
        content = stages.inventory(old)
        staged = stages.stage(store, recorded)
        prepared.prepare(store, recorded)
        applying.begin(store, recorded)
        applying.publish(store, recorded)
        materialized.materialize(store, recorded)
        commit(store, recorded)
        complete(store, recorded)
        assert prepared.identities(old) == native and stages.inventory(old) == content
        with closing(saves.connect(path)) as db:
            assert sorted(
                db.execute(
                    "SELECT operation,plan,token,sealed FROM copy_out_completed_attempt"
                ).fetchall()
            ) == sorted(
                [
                    (staged.claim.operation.raw, recorded.identity.raw, old_token, 0),
                    (
                        staged.claim.operation.raw,
                        recorded.identity.raw,
                        staged.claim.token.raw,
                        1,
                    ),
                ]
            )
            with pytest.raises(
                sqlite3.IntegrityError, match="already has a sealed stage"
            ):
                db.execute(
                    "INSERT INTO copy_out_stage_attempt VALUES(?,?)",
                    (b"x" * 16, recorded.identity.raw),
                )


def test_completed_result_preserves_exact_save_occurrence_and_independent_new_plan(
    source,
):
    store, path, _, dest, target, recorded, staged, _, proof = source
    result = commit(store, recorded)
    done = complete(store, recorded)
    repeated = stages.saves.save_directory(
        store, target, b"same State at a later occurrence"
    )
    assert repeated.snapshot == proof.state and repeated.capture != result.target
    other = store.plan_copy_out(
        repeated.capture,
        target_state=repeated.snapshot,
        destination=dest.with_name("other"),
        key=b"new independent plan",
    )
    assert commit(store, recorded) == result and complete(store, recorded) == done
    assert store.workspace(SPACE).cursor == repeated.capture
    assert_owner(path, recorded, staged, completed=True)
    with closing(saves.connect(path)) as db:
        assert db.execute(
            "SELECT owner_kind,owner,operation,root FROM copy_out_root_pin WHERE plan=?",
            (other.identity.raw,),
        ).fetchall() == [("pending", other.identity.raw, None, proof.state.raw)]
        assert db.execute("SELECT count(*) FROM copy_out_root_pin").fetchone() == (2,)


def test_sql_scope_and_immutability_protect_result_retention_and_pause_history(source):
    store, path, _, _, _, recorded, staged, _, proof = source
    with pytest.raises(StoreError, match="InvalidStore"):
        CopyOutMaterializedReader.open(path, REPO)
    with closing(saves.connect(path)) as db:
        with pytest.raises(sqlite3.IntegrityError, match="unpaused Materialized proof"):
            db.execute(
                "INSERT INTO copy_out_result VALUES(?,?)",
                (recorded.identity.raw, b"x" * 32),
            )
        with pytest.raises(
            sqlite3.IntegrityError, match="exact pending Materialized proof"
        ):
            db.execute(
                "INSERT INTO copy_out_result_pause VALUES(?,?)",
                (recorded.identity.raw, b"x" * 32),
            )
        with pytest.raises(sqlite3.IntegrityError, match="pending root"):
            db.execute(
                "INSERT INTO copy_out_completed VALUES(?,?,?,?,?)",
                (
                    recorded.identity.raw,
                    proof.evidence,
                    staged.claim.operation.raw,
                    staged.claim.token.raw,
                    proof.state.raw,
                ),
            )
    commit(store, recorded)
    correct = (
        recorded.identity.raw,
        proof.evidence,
        staged.claim.operation.raw,
        staged.claim.token.raw,
        proof.state.raw,
    )
    with closing(saves.connect(path)) as db:
        for index in range(5):
            wrong = list(correct)
            wrong[index] = b"x" * len(wrong[index])
            with pytest.raises(sqlite3.IntegrityError, match="pending root"):
                db.execute("INSERT INTO copy_out_completed VALUES(?,?,?,?,?)", wrong)
        with pytest.raises(sqlite3.IntegrityError, match="exact pending result"):
            db.execute(
                "INSERT INTO copy_out_completion_pause VALUES(?,?)",
                (recorded.identity.raw, b"x" * 32),
            )
    complete(store, recorded)
    with closing(saves.connect(path)) as db:
        for table in ("copy_out_result", "copy_out_completed"):
            with pytest.raises(
                sqlite3.IntegrityError, match="immutable copy-out result or retention"
            ):
                db.execute(f"UPDATE {table} SET plan=plan")
            with pytest.raises(
                sqlite3.IntegrityError, match="retained copy-out result or retention"
            ):
                db.execute(f"DELETE FROM {table}")
        with pytest.raises(
            sqlite3.IntegrityError, match="exact pending Materialized proof"
        ):
            db.execute(
                "INSERT INTO copy_out_result_pause VALUES(?,?)",
                (recorded.identity.raw, proof.evidence),
            )
        with pytest.raises(sqlite3.IntegrityError, match="exact pending result"):
            db.execute(
                "INSERT INTO copy_out_completion_pause VALUES(?,?)",
                (recorded.identity.raw, proof.evidence),
            )
    assert_owner(path, recorded, staged, completed=True)
