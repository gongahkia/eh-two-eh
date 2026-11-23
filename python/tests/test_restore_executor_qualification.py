"""Exercise the applicable frozen N01–N15 gates through the full attached writer."""

import errno
import importlib
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
import test_restore_committed_store as committed
import test_restore_prepared_store as prepared
from yeokcham import content
from yeokcham.attachment_control import AttachmentToken
from yeokcham.attachment_writer import AttachmentReceipt
from yeokcham.identities import CaptureId, SnapshotId
from yeokcham.object_files import StoreError
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_operation_store import RestoreOperation
from yeokcham.restore_partial_recovery_store import RestorePartialRecoveryStore
from yeokcham.restore_recovery_control import RecoveryConfirmation
from yeokcham.restore_staged_plan import StagedRestore

REPO, SPACE, KEY = prepared.REPO, prepared.SPACE, prepared.KEY
probe = prepared.probe
O, T, U = b"original\n", b"target\n", b"external\n"


@contextmanager
def attached(root, *, store_type=RestorePartialRecoveryStore):
    root.mkdir(mode=0o700, exist_ok=True)
    path, parent, provision = (root / name for name in ("store", "live", "provision"))
    for directory in (parent, provision):
        directory.mkdir(mode=0o700)
    with store_type.initialize(path, REPO) as store:
        store.register_workspace(SPACE)
        receipt = store.attach(
            SPACE,
            parent=parent,
            staging=provision,
            leaf=b"work",
            key=b"attach",
            token=AttachmentToken(b"q" * 16),
        )
        yield store, path, parent / "work", receipt


@dataclass(frozen=True)
class Restore:
    store: RestorePartialRecoveryStore
    path: Path
    work: Path
    operation: RestoreOperation
    staged: StagedRestore
    target: CaptureId
    state: SnapshotId
    key: bytes

    @property
    def slots(self):
        return prepared.generation(self.path, self.operation)

    def prepare(self):
        return self.store.prepare_restore(
            SPACE, key=self.key, expected_serial=0, plan=self.staged.identity
        )

    def begin(self):
        return self.store.begin_applying(
            SPACE,
            key=self.key,
            expected_serial=1,
            confirmation=RestoreConfirmation(
                self.operation.identity, self.staged.identity, self.staged.nonce
            ),
        )

    def apply(self, serial):
        return self.store.apply_next(SPACE, key=self.key, expected_serial=serial)

    def materialize(self, serial):
        return self.store.materialize_restore(
            SPACE, key=self.key, expected_serial=serial
        )

    def commit(self, serial):
        return self.store.commit_restore(SPACE, key=self.key, expected_serial=serial)

    def complete(self, serial):
        return self.store.complete_restore(SPACE, key=self.key, expected_serial=serial)

    def apply_all(self):
        serial = self.begin().progress.serial
        while serial < 2 + len(self.staged.actions):
            result = self.apply(serial)
            assert result.pair is not None
            serial = result.operation.progress.serial
        return serial

    def rows(self, sql, *params):
        return rows(self.path, sql, *params)

    def events(self):
        return self.rows(
            "SELECT serial,phase,action,reason FROM restore_operation_event WHERE operation=? ORDER BY serial",
            self.operation.identity.raw,
        )

    def pins(self, *, completed=False):
        table = "restore_completed_pin" if completed else "restore_operation_root"
        return set(
            self.rows(
                f"SELECT role,root FROM {table} WHERE operation=?",
                self.operation.identity.raw,
            )
        )

    def owner(self):
        return self.rows(
            "SELECT operation FROM restore_active_owner WHERE space=?", SPACE.raw
        )

    def objects(self, role):
        (root,) = {root for pin, root in self.pins() if pin == role}
        verifier = content.Verifier(
            lambda identity: (self.path / "objects" / identity.hex()).read_bytes()
        )
        return verifier.snapshot(SnapshotId(root))


def rows(path, sql, *params):
    with closing(
        sqlite3.connect((path / "metadata.sqlite3").as_uri() + "?mode=ro", uri=True)
    ) as db:
        return db.execute(sql, params).fetchall()


def stage(store, path, work, attachment: AttachmentReceipt, target, key=KEY):
    store.record_plan(
        expected=store.workspace(SPACE),
        attachment=attachment,
        target=target.capture,
        target_state=target.snapshot,
        key=key,
    )
    operation = store.start_operation(SPACE, key=key)
    store.retain_state(
        SPACE, key=key, capture_key=prepared.CHECKPOINT, expected_serial=0
    )
    staged = store.stage_restore(
        SPACE,
        key=key,
        capture_key=prepared.CHECKPOINT,
        expected_serial=0,
    )
    return Restore(
        store, path, work, operation, staged, target.capture, target.snapshot, key
    )


@contextmanager
def pair(root, *, second=False):
    with attached(root) as (store, path, work, attachment):
        target = root / "target"
        target.mkdir()
        (target / "f").write_bytes(T)
        (work / "f").write_bytes(O)
        if second:
            (target / "g").write_bytes(b"second target\n")
            (work / "g").write_bytes(b"second original\n")
        selected = prepared.save_directory(store, target, b"target")
        prepared.plans.save(
            store, b"baseline differs from the live original", b"current"
        )
        yield stage(store, path, work, attachment, selected)


_WORKER = """
import os
import signal
import sqlite3
import sys
from pathlib import Path

from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.object_files import StoreError
from yeokcham.restore_partial_recovery_store import RestorePartialRecoveryStore
from yeokcham.restore_staged_plan import StagedPlanId

path, method, serial, cut, key, plan = sys.argv[1:]
path = Path(path)
mode = os.environ.get('YEOKCHAM_QUALIFY_SQL_FAULT')
with RestorePartialRecoveryStore.open(path, RepositoryId(b'r'*32)) as store:
    def boundary(event):
        if event == cut:
            if mode is None:
                os.kill(os.getpid(), signal.SIGKILL)
            suffix = '' if mode == 'full-write' else '-journal'
            os.environ['M1B1_FAULT_FILE'] = str(path / ('metadata.sqlite3' + suffix))
            os.environ['M1B1_FAULT_MODE'] = mode

    store._metadata._event = boundary
    args = dict(key=bytes.fromhex(key), expected_serial=int(serial))
    if method == 'prepare_restore':
        args['plan'] = StagedPlanId(bytes.fromhex(plan))
    try:
        getattr(store, method)(WorkspaceId(b'w'*16), **args)
    except StoreError as error:
        if mode is None:
            raise
        assert error.code == 'UncertainCommit', error
        expected = sqlite3.SQLITE_FULL if mode == 'full-write' else sqlite3.SQLITE_IOERR
        assert error.__cause__.sqlite_errorcode & 255 == expected
        sys.exit(74)
"""


def run_worker(restore, method, serial, cut, *, env=None):
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            _WORKER,
            str(restore.path),
            method,
            str(serial),
            cut,
            restore.key.hex(),
            restore.staged.identity.hex(),
        ],
        capture_output=True,
        env=env,
        timeout=30,
        check=False,
    )


def kill(restore, method, serial, cut):
    child = run_worker(restore, method, serial, cut)
    assert child.returncode == -signal.SIGKILL, child.stderr


def inode(path):
    info = path.lstat()
    return info.st_dev, info.st_ino


def test_n01_prepared_survives_lost_response_and_cancels_without_moving(tmp_path):
    with pair(tmp_path) as restore:
        live, slot = restore.work / "f", restore.slots / "0"
        original, staged = inode(live), inode(slot)
        pins = restore.pins()
        kill(restore, "prepare_restore", 0, "restore-prepared-committed")
        assert restore.events()[-1] == (1, "prepared", "prepare", None)
        assert restore.owner() == [(restore.operation.identity.raw,)]
        assert restore.objects("working")[b"f",].data == O
        assert restore.objects("target")[b"f",].data == T
        assert restore.prepare().operation.progress.serial == 1
        receipt = restore.store.cancel_restore(SPACE, key=KEY, expected_serial=1)
        assert receipt.operation.progress.serial == 2
        assert (
            restore.events()[-1] == (2, "cancelled", "cancel", None)
            and not restore.owner()
        )
        assert (inode(live), inode(slot), live.read_bytes(), slot.read_bytes()) == (
            original,
            staged,
            O,
            T,
        )
        assert restore.rows("SELECT operation,serial FROM restore_cancelled") == [
            (restore.operation.identity.raw, 2)
        ]
        assert restore.pins() == pins


@pytest.mark.parametrize("second", (False, True), ids=("N02-exchange", "N03-prefix"))
def test_post_pair_resume_after_process_death(tmp_path, second):
    with pair(tmp_path, second=second) as restore:
        restore.prepare()
        restore.begin()
        live, slot = restore.work / "f", restore.slots / "0"
        original, staged = inode(live), inode(slot)
        kill(restore, "apply_next", 2, "restore-action-renamed")
        assert restore.events()[-1] == (2, "applying", "apply", None)
        assert restore.rows("SELECT ordinal,serial FROM restore_applied_pair") == []
        assert (inode(live), inode(slot), live.read_bytes(), slot.read_bytes()) == (
            staged,
            original,
            T,
            O,
        )
        if second:
            other_live, other_stage = restore.work / "g", restore.slots / "1"
            other_original, other_target = inode(other_live), inode(other_stage)
            assert other_live.read_bytes() == b"second original\n"
            assert other_stage.read_bytes() == b"second target\n"
        with pytest.raises(StoreError, match="Busy"):
            prepared.plans.save(
                restore.store, b"no ordinary partial-tree Save", b"ordinary"
            )
        assert (
            restore.objects("working")[b"f",].data == O
            and restore.objects("target")[b"f",].data == T
        )
        recovered = restore.apply(2)
        assert restore.apply(2) == recovered
        assert (inode(live), inode(slot), live.read_bytes(), slot.read_bytes()) == (
            staged,
            original,
            T,
            O,
        )
        assert restore.rows("SELECT ordinal,serial FROM restore_applied_pair") == [
            (0, 3)
        ]
        if second:
            assert (inode(other_live), inode(other_stage)) == (
                other_original,
                other_target,
            )
            restore.apply(3)
            assert (inode(other_live), inode(other_stage)) == (
                other_target,
                other_original,
            )
            assert restore.rows(
                "SELECT ordinal,serial FROM restore_applied_pair ORDER BY ordinal"
            ) == [(0, 3), (1, 4)]


@pytest.mark.parametrize("side", ("live", "retained"), ids=("N04-live", "N05-old-fd"))
def test_mutated_live_or_retained_bytes_stay_pinned_in_recovery(tmp_path, side):
    with pair(tmp_path) as restore:
        restore.prepare()
        live, slot = restore.work / "f", restore.slots / "0"
        with live.open("r+b", buffering=0) as original:
            serial = restore.apply_all()
            if side == "live":
                live.write_bytes(U)
            else:
                before = slot.stat()
                assert os.fstat(original.fileno()).st_ino == before.st_ino
                assert original.write(U) == len(O)
                os.fsync(original.fileno())
                os.utime(original.fileno(), ns=(before.st_atime_ns, before.st_mtime_ns))
                now = slot.stat()
                assert (now.st_ino, now.st_size, now.st_mtime_ns) == (
                    before.st_ino,
                    before.st_size,
                    before.st_mtime_ns,
                )
        identities = inode(live), inode(slot)
        expected = (U, O) if side == "live" else (T, U)
        paused = restore.materialize(serial)
        reason = "target-unverified" if side == "live" else "retention-unverified"
        assert paused.proof is None and restore.events()[-1] == (
            serial + 1,
            "paused",
            "materialize-pause",
            reason,
        )
        assert restore.rows("SELECT serial FROM restore_materialized") == []
        assert restore.owner() == [(restore.operation.identity.raw,)]
        assert (
            restore.objects("target")[b"f",].data == T
            and restore.objects("working")[b"f",].data == O
        )
        draft = restore.store.prepare_recovery(
            SPACE, key=KEY, expected_serial=serial + 1
        )
        assert ("recovery-live", draft.observed_state.raw) in restore.pins()
        assert ("recovery-stage", draft.stage_state.raw) in restore.pins()
        assert restore.objects("recovery-live")[b"f",].data == expected[0]
        assert restore.objects("recovery-stage")[b"0",].data == expected[1]
        assert restore.materialize(serial) == paused
        intent = draft.intent
        confirmed = restore.store.begin_recovery(
            SPACE,
            key=KEY,
            expected_serial=serial + 1,
            confirmation=RecoveryConfirmation(
                intent.operation, intent.generation, intent.identity, intent.nonce
            ),
        )
        recovery_serial = confirmed.operation.progress.serial
        assert restore.materialize(recovery_serial).proof is not None
        assert restore.commit(recovery_serial + 1).receipt is not None
        assert restore.complete(recovery_serial + 2).receipt is not None
        assert not restore.owner() and restore.pins(completed=True) == restore.pins()
        assert (live.read_bytes(), slot.read_bytes()) == expected
        assert (inode(live), inode(slot)) == identities


def test_n06_materialized_refuses_stale_private_space_without_replay(tmp_path):
    with pair(tmp_path) as restore:
        restore.prepare()
        serial = restore.apply_all()
        proof = restore.materialize(serial)
        assert proof.proof is not None
        current = restore.store.workspace(SPACE)
        live, slot = restore.work / "f", restore.slots / "0"
        live.write_bytes(U)
        identities = inode(live), inode(slot)
        committed.set_space_counter(restore.path, "version", current.version + 1)
        result = restore.commit(serial + 1)
        assert result.receipt is None
        assert restore.events()[-1] == (
            serial + 2,
            "paused",
            "commit-pause",
            "space-changed",
        )
        assert restore.rows("SELECT cursor,version FROM space") == [
            (current.cursor.sequence, current.version + 1)
        ]
        assert len(restore.rows("SELECT seq FROM save")) == 2
        assert restore.rows("SELECT serial FROM restore_committed") == []
        assert restore.rows("SELECT serial FROM restore_materialized") == [
            (serial + 1,)
        ]
        assert (live.read_bytes(), slot.read_bytes()) == (U, O)
        assert (inode(live), inode(slot)) == identities
        assert restore.objects("target")[b"f",].data == T
        assert restore.owner() == [(restore.operation.identity.raw,)]


def test_n07_lost_switch_reply_and_later_edit_only_finish_metadata(tmp_path):
    with pair(tmp_path) as restore:
        restore.prepare()
        serial = restore.apply_all()
        assert restore.materialize(serial).proof is not None
        version = restore.store.workspace(SPACE).version
        kill(restore, "commit_restore", serial + 1, "restore-commit-committed")
        live, slot = restore.work / "f", restore.slots / "0"
        live.write_bytes(U)
        identities = inode(live), inode(slot)
        event = restore.commit(serial + 1)
        assert event.receipt is not None
        assert restore.rows(
            "SELECT operation,key,target_seq,target_state,version FROM restore_committed"
        ) == [
            (
                restore.operation.identity.raw,
                KEY,
                restore.target.sequence,
                restore.state.raw,
                version + 1,
            )
        ]
        assert len(restore.rows("SELECT seq FROM save")) == 3
        done = restore.complete(serial + 2)
        assert done.receipt is not None and restore.complete(serial + 2) == done
        assert restore.commit(serial + 1) == event
        assert restore.rows("SELECT cursor,version FROM space") == [
            (restore.target.sequence, version + 1)
        ]
        assert restore.rows("PRAGMA foreign_key_check") == []
        assert not restore.owner() and restore.pins(completed=True) == restore.pins()
        assert (live.read_bytes(), slot.read_bytes()) == (U, O)
        assert (inode(live), inode(slot)) == identities


def test_n10_n11_relocated_root_and_foreign_marker_copy_remain_separate(tmp_path):
    with pair(tmp_path) as restore:
        restore.prepare()
        serial = restore.apply_all()
        retained = restore.slots / "0"
        root_key, original = inode(restore.work), inode(retained)
        moved = restore.work.with_name("relocated")
        restore.work.rename(moved)
        restore.work.mkdir()
        (restore.work / "f").write_bytes(U)
        shutil.copytree(moved / ".yeokcham-v2", restore.work / ".yeokcham-v2")
        marker = restore.work / ".yeokcham-v2" / "attachment.cbor"
        forged = marker.read_bytes()
        foreign = inode(restore.work)

        paused = restore.materialize(serial)
        assert paused.proof is None
        assert restore.events()[-1][1:3] == ("paused", "materialize-pause")
        assert restore.rows("SELECT serial FROM restore_materialized") == []
        assert restore.owner() == [(restore.operation.identity.raw,)]
        assert (inode(moved), inode(retained), inode(restore.work)) == (
            root_key,
            original,
            foreign,
        )
        assert (
            (moved / "f").read_bytes(),
            retained.read_bytes(),
            (restore.work / "f").read_bytes(),
        ) == (T, O, U)
        assert marker.read_bytes() == forged


@pytest.mark.parametrize(
    "mismatch", (False, True), ids=("exact", "same-metadata-mismatch")
)
def test_n13_full_bytes_discriminate_benign_mtime_from_real_change(tmp_path, mismatch):
    with pair(tmp_path) as restore:
        restore.prepare()
        serial = restore.apply_all()
        live = restore.work / "f"
        before = live.stat()
        times = (before.st_atime_ns, before.st_mtime_ns - 1_000_000_000)
        os.utime(live, ns=times)
        if mismatch:
            live.write_bytes(b"mutant\n")
            os.utime(live, ns=times)
        changed = live.stat()
        assert (changed.st_ino, changed.st_size, changed.st_mtime_ns) == (
            before.st_ino,
            before.st_size,
            times[1],
        )
        result = restore.materialize(serial)
        assert (result.proof is None) == mismatch
        assert restore.events()[-1][1:3] == (
            ("paused", "materialize-pause")
            if mismatch
            else ("materialized", "materialize")
        )
        assert restore.rows("SELECT serial FROM restore_materialized") == (
            [] if mismatch else [(serial + 1,)]
        )
        assert live.read_bytes() == (b"mutant\n" if mismatch else T)
        assert (restore.slots / "0").read_bytes() == O


def test_n14_file_directory_deletion_raw_names_and_chunked_payload(tmp_path):
    with attached(tmp_path) as (store, path, work, receipt):
        target = tmp_path / "target"
        tree = target / "convert"
        tree.mkdir(parents=True)
        (tree / "empty").mkdir()
        data = b"text\r\n\0" + bytes(range(256)) * 4096
        name = b"raw-\xff"
        raw_file = tree / os.fsdecode(name)
        raw_file.write_bytes(data)
        raw_file.chmod(0o755)
        os.symlink(name, os.fsencode(tree / "link"))
        desired = prepared.save_directory(store, target, b"fidelity")

        (work / "convert").write_bytes(O)
        (work / "remove").mkdir()
        os.symlink(b"../loose-\xfe", os.fsencode(work / "remove" / "original"))
        (work / "untracked.tmp").write_bytes(U)
        (work / ".git").mkdir()
        (work / ".git" / "config").write_bytes(b"external metadata")
        prepared.plans.save(store, b"different baseline", b"baseline")
        restore = stage(store, path, work, receipt, desired)
        original = inode(work / "convert")
        original_link = inode(work / "remove" / "original")
        assert os.readlink(os.fsencode(restore.slots / "0" / "link")) == name
        assert (restore.slots / "0" / os.fsdecode(name)).read_bytes() == data
        restore.prepare()
        serial = restore.apply_all()
        installed = work / "convert"
        actual = installed / os.fsdecode(name)
        assert set(os.listdir(os.fsencode(installed))) == {b"empty", b"link", name}
        assert not list((installed / "empty").iterdir())
        assert os.readlink(os.fsencode(installed / "link")) == name
        assert actual.read_bytes() == data and actual.stat().st_mode & 0o111
        assert (
            inode(restore.slots / "0") == original
            and (restore.slots / "0").read_bytes() == O
        )
        moved_link = restore.slots / "1" / "original"
        assert inode(moved_link) == original_link
        assert os.readlink(os.fsencode(moved_link)) == b"../loose-\xfe"
        assert not (work / "remove").exists() and not (work / "untracked.tmp").exists()
        assert (restore.slots / "2").read_bytes() == U
        assert (work / ".git" / "config").read_bytes() == b"external metadata"
        assert restore.materialize(serial).proof is not None
        assert restore.rows("SELECT state FROM restore_materialized") == [
            (desired.snapshot.raw,)
        ]
        assert restore.commit(serial + 1).receipt is not None
        assert restore.complete(serial + 2).receipt is not None
        assert not restore.owner() and restore.pins(completed=True) == restore.pins()


def test_n15_object_write_enospc_after_rename_preserves_physical_pair(
    tmp_path, monkeypatch
):
    with pair(tmp_path) as restore:
        restore.prepare()
        restore.begin()
        live, slot = restore.work / "f", restore.slots / "0"
        original, staged = inode(live), inode(slot)
        roots = restore.pins()
        write = os.write
        renames, failures = [], []

        def observe(event):
            if event == "restore-action-renamed":
                renames.append(event)

        def full(fd, raw):
            if renames and os.readlink(f"/proc/self/fd/{fd}").startswith(
                str(restore.path / "objects" / ".stage-")
            ):
                failures.append(fd)
                raise OSError(errno.ENOSPC, "injected object write capacity failure")
            return write(fd, raw)

        with monkeypatch.context() as patch:
            patch.setattr(restore.store._metadata, "_event", observe)
            patch.setattr(os, "write", full)
            outcome = restore.apply(2)
        assert len(renames) == len(failures) == 1
        assert outcome.pair is None
        assert restore.events()[-1] == (3, "paused", "apply-pause", "pair-unverified")
        assert restore.rows("SELECT ordinal FROM restore_applied_pair") == []
        assert restore.rows("SELECT serial FROM restore_materialized") == []
        assert (
            restore.owner() == [(restore.operation.identity.raw,)]
            and restore.pins() == roots
        )
        assert (inode(live), inode(slot), live.read_bytes(), slot.read_bytes()) == (
            staged,
            original,
            T,
            O,
        )
        assert restore.apply(2) == outcome
        resumed = restore.store.resume_applying(SPACE, key=KEY, expected_serial=3)
        assert restore.apply(resumed.progress.serial).pair is not None
        assert (inode(live), inode(slot)) == (staged, original)


def test_n12_attachment_refuses_an_empty_directory_with_an_open_descriptor(tmp_path):
    path, parent, staging = (
        tmp_path / name for name in ("store", "parent", "provision")
    )
    for directory in (parent, staging):
        directory.mkdir(mode=0o700)
    existing = parent / "existing"
    existing.mkdir(mode=0o700)
    descriptor = os.open(existing, os.O_DIRECTORY | os.O_RDONLY)
    try:
        with RestorePartialRecoveryStore.initialize(path, REPO) as store:
            store.register_workspace(SPACE)
            with pytest.raises(StoreError, match="RecoveryRequired"):
                store.attach(
                    SPACE,
                    parent=parent,
                    staging=staging,
                    leaf=b"existing",
                    key=b"existing",
                    token=AttachmentToken(b"e" * 16),
                )
            assert rows(path, "SELECT id FROM attachment_claim") == []
            assert os.listdir(descriptor) == [] and list(existing.iterdir()) == []
            held = os.fstat(descriptor)
            assert inode(existing) == (held.st_dev, held.st_ino)
            assert list(staging.iterdir()) == []

            store.attach(
                SPACE,
                parent=parent,
                staging=staging,
                leaf=b"absent",
                key=b"absent",
                token=AttachmentToken(b"a" * 16),
            )
        assert rows(path, "SELECT count(*) FROM attachment_active") == [(1,)]
        assert inode(parent / "absent") != inode(existing)
        assert os.listdir(descriptor) == [] and list(existing.iterdir()) == []
    finally:
        os.close(descriptor)


def test_n14_unsupported_ignore_rules_refuse_before_retention_or_staging(tmp_path):
    with attached(tmp_path) as (store, path, work, attachment):
        target = prepared.plans.save(store, T, b"target")
        prepared.plans.save(store, O, b"source")
        store.record_plan(
            expected=store.workspace(SPACE),
            attachment=attachment,
            target=target.capture,
            target_state=target.snapshot,
            key=KEY,
        )
        original = work / "precious.tmp"
        original.write_bytes(U)
        inode_before = inode(original)
        (work / ".yeokchamignore").write_bytes(b"*.tmp\n")
        store.start_operation(SPACE, key=KEY)
        with pytest.raises(StoreError, match="IgnoreUnsupported"):
            store.retain_state(
                SPACE, key=KEY, capture_key=prepared.CHECKPOINT, expected_serial=0
            )
        assert rows(path, "SELECT serial,action FROM restore_operation_event") == [
            (0, "start")
        ]
        assert rows(path, "SELECT operation FROM restore_retention") == []
        assert rows(path, "SELECT operation FROM restore_staged") == []
        assert rows(path, "SELECT operation FROM restore_active_owner") == []
        assert inode(original) == inode_before and original.read_bytes() == U


@pytest.fixture(scope="module")
def sqlite_faults(tmp_path_factory, probe):
    path = tmp_path_factory.mktemp("actual-sql-faults") / "faults.so"
    importlib.import_module("persistent_attachment_boundaries").compile_faults(path)
    return path


_STEPS = (
    (0, "prepare", "prepare_restore", "restore-prepared"),
    (2, "apply", "apply_next", "restore-action"),
    (3, "materialize", "materialize_restore", "restore-materialized"),
    (4, "commit", "commit_restore", "restore-commit"),
    (5, "complete", "complete_restore", "restore-complete"),
)


def execute(restore, method, serial):
    if method == "prepare":
        return restore.prepare()
    return getattr(restore, method)(serial)


@pytest.mark.parametrize("mode", ("ioerr-sync", "full-write"))
@pytest.mark.parametrize("boundary", _STEPS, ids=[step[1] for step in _STEPS])
def test_n15_sqlite_sync_or_capacity_preserves_the_old_authority(
    tmp_path,
    sqlite_faults,
    mode,
    boundary,
):
    serial, method, entrypoint, transaction = boundary
    with pair(tmp_path) as restore:
        live, slot = restore.work / "f", restore.slots / "0"
        original, staged = inode(live), inode(slot)
        for prior, step, _, _ in _STEPS:
            if prior == serial:
                break
            execute(restore, step, prior)
            if step == "prepare":
                assert restore.begin().progress.serial == 2

        def sql_facts():
            return (
                restore.events(),
                restore.pins(),
                restore.pins(completed=True),
                restore.owner(),
                restore.rows("SELECT cursor,version,next_seq FROM space"),
                restore.rows("SELECT seq,parent,snapshot FROM save ORDER BY seq"),
                restore.rows("SELECT ordinal,serial FROM restore_applied_pair"),
                restore.rows("SELECT serial FROM restore_prepared"),
                restore.rows("SELECT serial FROM restore_materialized"),
                restore.rows("SELECT serial FROM restore_committed"),
                restore.rows("SELECT serial FROM restore_completed"),
            )

        before = sql_facts()
        child = run_worker(
            restore,
            entrypoint,
            serial,
            transaction + "-before-commit",
            env={
                **os.environ,
                "LD_PRELOAD": str(sqlite_faults),
                "YEOKCHAM_QUALIFY_SQL_FAULT": mode,
            },
        )
        assert child.returncode == 74 and b"injected" in child.stderr, child.stderr
        with RestorePartialRecoveryStore.open(restore.path, REPO) as reopened:
            assert sql_facts() == before
            assert restore.rows("PRAGMA foreign_key_check") == []
            assert (inode(live), inode(slot), live.read_bytes(), slot.read_bytes()) == (
                (staged, original, T, O) if serial >= 2 else (original, staged, O, T)
            )
            retried = replace(restore, store=reopened)
            result = execute(retried, method, serial)
            assert result.operation.progress.serial == serial + 1
            assert execute(retried, method, serial) == result
            assert (inode(live), inode(slot)) == (
                (staged, original) if serial >= 2 else (original, staged)
            )
            if method == "complete":
                assert (
                    not restore.owner()
                    and restore.pins(completed=True) == restore.pins()
                )
