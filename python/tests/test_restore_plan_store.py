"""Independent persistence, ownership and restart checks for restore intent."""

import importlib
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace

import pytest
import test_attachment_reader as reader_fixtures
from test_detached_store import objects
from yeokcham.attachment_control import AttachmentToken
from yeokcham.attachment_reader import AttachmentReader
from yeokcham.attachment_writer import AttachmentWriter
from yeokcham.errors import Code, ContentError
from yeokcham.identities import WorkspaceId
from yeokcham.object_files import StoreError
from yeokcham.restore_plan_store import RestorePlanReader, RestorePlanStore

REPO, SPACE = reader_fixtures.REPO, reader_fixtures.SPACE
probe = reader_fixtures.probe
OTHER = WorkspaceId(b"o" * 16)


def save(store, body, key, space=SPACE):
    snapshot, payload = objects(body)
    return store.append_capture(
        space, snapshot, payload.get, expected=store.workspace(space), key=key
    )


@pytest.fixture
def scenario(tmp_path):
    path = tmp_path / "store"
    parent = tmp_path / "work"
    staging = tmp_path / "staging"
    parent.mkdir(mode=0o700)
    staging.mkdir(mode=0o700)
    with RestorePlanStore.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        receipt = store.attach(
            SPACE,
            parent=parent,
            staging=staging,
            leaf=b"report",
            key=b"attach",
            token=AttachmentToken(os.urandom(16)),
        )
        target = save(store, b"earlier report", b"early")
        source = save(store, b"current report", b"current")
        original = {
            "expected": store.workspace(SPACE),
            "attachment": receipt,
            "target": target.capture,
            "target_state": target.snapshot,
            "key": b"restore request",
        }
        yield store, path, parent / "report", source, original


def connect(path):
    db = sqlite3.connect(path / "metadata.sqlite3", autocommit=True)
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA recursive_triggers=ON")
    return db


def test_records_bound_intent_without_changing_saves_or_working_files(scenario):
    store, path, work, source, args = scenario
    (work / "unsaved").write_bytes(b"preserve ordinary data")
    before = reader_fixtures.files(work)
    result = store.record_plan(**args)
    assert result.key == args["key"]
    assert result.intent.source == source.capture
    assert result.intent.source_state == source.snapshot
    assert result.intent.target == args["target"]
    assert result.intent.target_state == args["target_state"]
    assert result.intent.attachment_claim == args["attachment"].claim.raw
    assert result.intent.attachment_seal == args["attachment"].seal.raw
    assert store.workspace(SPACE) == args["expected"]
    assert reader_fixtures.files(work) == before
    with closing(connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute(
            "SELECT id,space,key,source_seq,source_state,target_seq,target_state,wire FROM restore_plan_intent"
        ).fetchall() == [
            (
                result.identity.raw,
                SPACE.raw,
                args["key"],
                source.capture.sequence,
                source.snapshot.raw,
                args["target"].sequence,
                args["target_state"].raw,
                result.intent.encode(),
            )
        ]
    with RestorePlanReader.open(path, REPO) as reader:
        assert reader.inspect_plan(SPACE, b"missing") is None
        assert reader.inspect_plan(SPACE, args["key"]) == result
        assert tuple(item.identity for item in reader.history(SPACE)) == (
            args["target"],
            source.capture,
        )
        assert reader.read_snapshot(result.intent.target)


def test_original_key_replay_remains_historical_after_space_and_root_move(scenario):
    store, path, work, source, args = scenario
    historical = store.record_plan(**args)
    with pytest.raises(StoreError, match="RequestMismatch"):
        store.record_plan(**(args | {"key": b"another key"}))
    moved = work.with_name("moved")
    work.rename(moved)
    later = save(store, b"later report", b"later")
    assert store.record_plan(**args) == historical
    with pytest.raises(StoreError, match="RequestMismatch"):
        store.record_plan(
            **(args | {"target": source.capture, "target_state": source.snapshot})
        )
    with pytest.raises(StoreError, match="Stale"):
        store.record_plan(**(args | {"key": b"new stale request"}))
    with pytest.raises(StoreError, match="RecoveryRequired"):
        store.record_plan(
            **(
                args
                | {"key": b"new relocated request", "expected": store.workspace(SPACE)}
            )
        )
    with RestorePlanReader.open(path, REPO) as reader:
        assert reader.inspect_plan(SPACE, args["key"]) == historical
        assert reader.history(SPACE)[-1].identity == later.capture
    assert moved.is_dir() and not work.exists()


def test_refuses_wrong_attachment_target_and_missing_retention_input(scenario):
    store, path, _, source, args = scenario
    with pytest.raises(StoreError, match="IdentityMismatch"):
        store.record_plan(
            **(
                args
                | {
                    "attachment": replace(
                        args["attachment"],
                        claim=type(args["attachment"].claim)(bytes(32)),
                    )
                }
            )
        )
    with pytest.raises(ContentError) as wrong:
        store.record_plan(**(args | {"target_state": source.snapshot}))
    assert wrong.value.code is Code.INVALID_CONTENT
    store.register_workspace(OTHER)
    other = save(store, b"unsafe target in another Space", b"other", OTHER)
    with pytest.raises(ContentError) as foreign:
        store.record_plan(
            **(args | {"target": other.capture, "target_state": other.snapshot})
        )
    assert foreign.value.code is Code.INVALID_CONTENT
    (path / "objects" / args["target_state"].hex()).rename(
        path.parent / "removed-object"
    )
    with pytest.raises(ContentError) as missing:
        store.record_plan(**args)
    assert missing.value.code is Code.UNAVAILABLE
    with closing(connect(path)) as db:
        assert db.execute("SELECT count(*) FROM restore_plan_intent").fetchone() == (0,)


def test_profile_is_separate_and_sql_owns_exact_immutable_inputs(scenario, tmp_path):
    store, path, _, _, args = scenario
    result = store.record_plan(**args)
    for old in (AttachmentReader, AttachmentWriter):
        with pytest.raises(StoreError, match="InvalidStore"):
            old.open(path, REPO)
    older = tmp_path / "old-attached-profile"
    with AttachmentWriter.initialize(older, REPO):
        pass
    with pytest.raises(StoreError, match="InvalidStore"):
        RestorePlanStore.open(older, REPO)
    with closing(connect(path)) as db:
        for sql, parameters in (
            ("DELETE FROM restore_plan_intent", ()),
            ("UPDATE restore_plan_intent SET wire=x'00'", ()),
            (
                "INSERT OR REPLACE INTO restore_plan_intent SELECT * FROM restore_plan_intent",
                (),
            ),
            (
                "DELETE FROM save WHERE space=? AND seq=?",
                (SPACE.raw, result.intent.target.sequence),
            ),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql, parameters)
        row = list(db.execute("SELECT * FROM restore_plan_intent").fetchone())
        rows = list(db.execute("PRAGMA table_info(restore_plan_intent)"))
        columns = {info[1]: info[0] for info in rows}
        row[columns["id"]] = bytes(32)
        row[columns["key"]] = b"raw insertion"
        for column, corrupted in (
            ("expected_version", result.intent.version + 1),
            ("attachment_token", bytes(16)),
            ("target_state", bytes(32)),
        ):
            wrong = row.copy()
            wrong[columns[column]] = corrupted
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(
                    "INSERT INTO restore_plan_intent VALUES("
                    + ",".join("?" for _ in wrong)
                    + ")",
                    wrong,
                )
        assert db.execute("SELECT count(*) FROM restore_plan_intent").fetchone() == (1,)


def test_original_key_is_scoped_to_each_space(scenario):
    store, path, work, _, args = scenario
    primary = store.record_plan(**args)
    store.register_workspace(OTHER)
    peer_attachment = store.attach(
        OTHER,
        parent=work.parent,
        staging=path.parent / "staging",
        leaf=b"parallel",
        key=b"attach",
        token=AttachmentToken(os.urandom(16)),
    )
    target = save(store, b"peer target", b"early", OTHER)
    save(store, b"peer current", b"current", OTHER)
    peer = store.record_plan(
        expected=store.workspace(OTHER),
        attachment=peer_attachment,
        target=target.capture,
        target_state=target.snapshot,
        key=args["key"],
    )
    assert peer.identity != primary.identity
    with RestorePlanReader.open(path, REPO) as reader:
        assert reader.inspect_plan(SPACE, args["key"]) == primary
        assert reader.inspect_plan(OTHER, args["key"]) == peer


def test_reader_refuses_damaged_projection_without_hiding_exact_saves(scenario):
    store, path, _, source, args = scenario
    record = store.record_plan(**args)
    with closing(connect(path)) as db:
        guard = db.execute(
            "SELECT sql FROM sqlite_schema WHERE name='restore_plan_no_update'"
        ).fetchone()[0]
        db.execute("BEGIN IMMEDIATE")
        db.execute("DROP TRIGGER restore_plan_no_update")
        db.execute("UPDATE restore_plan_intent SET wire=x'80'")
        db.execute(guard)
        db.execute("COMMIT")
    with RestorePlanReader.open(path, REPO) as reader:
        with pytest.raises(StoreError, match="InvalidStore"):
            reader.inspect_plan(SPACE, record.key)
        assert reader.history(SPACE)[-1].identity == source.capture
    with pytest.raises(StoreError, match="InvalidStore"):
        store.record_plan(**args)


def _command(path, args, mode):
    code = """
import os,sys
from pathlib import Path
from yeokcham.attachment_control import AttachmentClaimId,AttachmentSealId
from yeokcham.attachment_writer import AttachmentReceipt
from yeokcham.identities import CaptureId,RepositoryId,SnapshotId,WorkspaceId
from yeokcham.restore_plan_store import RestorePlanStore
space=WorkspaceId(b'w'*16)
with RestorePlanStore.open(Path(sys.argv[1]),RepositoryId(b'r'*32),timeout=5) as store:
    result=store.record_plan(expected=store.workspace(space),
        attachment=AttachmentReceipt(AttachmentClaimId.from_hex(sys.argv[2]),AttachmentSealId.from_hex(sys.argv[3])),
        target=CaptureId(space,int(sys.argv[4])),target_state=SnapshotId.from_hex(sys.argv[5]),
        key=bytes.fromhex(sys.argv[6]))
    if sys.argv[7]=='lose':
        os._exit(73)
    print(result.identity.hex())
"""
    return [
        sys.executable,
        "-B",
        "-c",
        code,
        str(path),
        args["attachment"].claim.hex(),
        args["attachment"].seal.hex(),
        str(args["target"].sequence),
        args["target_state"].hex(),
        args["key"].hex(),
        mode,
    ]


def test_rollback_then_lost_response_and_concurrent_retry(scenario, tmp_path, probe):
    store, path, _, _, args = scenario
    fault = tmp_path / "commit.so"
    importlib.import_module("persistent_attachment_boundaries").compile_faults(fault)
    killed = subprocess.run(
        _command(path, args, "normal"),
        capture_output=True,
        check=False,
        timeout=30,
        env={
            **os.environ,
            "LD_PRELOAD": str(fault),
            "M1B1_FAULT_FILE": str(path / "metadata.sqlite3-journal"),
            "M1B1_FAULT_MODE": "kill-sync",
        },
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr
    assert b"SIGKILL at SQLite sync" in killed.stderr
    with pytest.raises(StoreError, match="RecoveryRequired"):
        RestorePlanReader.open(path, REPO)
    with RestorePlanStore.open(path, REPO) as recovered:
        assert recovered.workspace(SPACE) == args["expected"]
        with closing(connect(path)) as db:
            assert db.execute(
                "SELECT count(*) FROM restore_plan_intent"
            ).fetchone() == (0,)
    lost = subprocess.run(
        _command(path, args, "lose"), capture_output=True, check=False, timeout=30
    )
    assert lost.returncode == 73 and not lost.stdout, lost.stderr
    command = _command(path, args, "normal")
    with (
        subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as first,
        subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as second,
    ):
        outputs = [process.communicate(timeout=20) for process in (first, second)]
        assert first.returncode == second.returncode == 0, outputs
    result = store.record_plan(**args)
    assert all(
        output.decode().strip() == result.identity.hex() for output, _ in outputs
    )
    with closing(connect(path)) as db:
        assert db.execute("SELECT id FROM restore_plan_intent").fetchall() == [
            (result.identity.raw,)
        ]
