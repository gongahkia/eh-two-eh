"""Exercise byte-wise ignore rules through the managed Save boundary."""

import json
import os
import signal
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest
from test_managed_service import command
from test_restore_executor_qualification import REPO, SPACE, attached, stage
from yeokcham.errors import ContentError
from yeokcham.ignore_rules import IgnoreBudget, parse_rules, winner
from yeokcham.managed_capture import ManagedCaptureReader, ManagedCaptureStore
from yeokcham.managed_rebind import ReboundRestoreStore
from yeokcham.object_files import StoreError
from yeokcham.restore_operation_progress import OperationPhase


def test_bounded_rules_preserve_raw_path_and_source_line():
    rules = parse_rules(
        (b"nested",),
        b"# comment\r\n/[a-c]?.bin\r\n!ab.bin\r\n\\#raw\xff\nspace\\ \nx  \n",
    )
    budget = IgnoreBudget()
    assert winner(rules, (b"nested", b"ab.bin"), False, budget).line == 3
    assert winner(rules, (b"nested", b"deeper", b"b3.bin"), False, budget) is None
    for path, number in ((b"#raw\xff", 4), (b"space ", 5), (b"x", 6)):
        assert winner(rules, (b"nested", path), False, budget).line == number


def test_ignore_explain_reports_the_exact_winner_and_stops_at_excluded_ancestor(
    tmp_path,
):
    with attached(tmp_path, store_type=ManagedCaptureStore) as (store, path, work, _):
        rules = work / ".yeokchamignore"
        rules.write_bytes(b"*.tmp\n/private/\n/new/\n")
        (work / "nested").mkdir()
        (work / "private").mkdir()
        (work / "private" / ".yeokchamignore").write_bytes(b"[malformed")
        (work / "nested" / ".yeokchamignore").write_bytes(b"# comment\n!keep.tmp\n")
        before = store.workspace(SPACE)

        def explain(name, *flags):
            result = subprocess.check_output(
                command(path, "ignore-explain", SPACE.hex(), name, *flags),
                timeout=40,
            )
            return json.loads(result)

        assert explain("nested/keep.tmp") == {
            "ignored": False,
            "matched_path_hex": b"nested/keep.tmp".hex(),
            "rule_path": "nested/.yeokchamignore",
            "rule_line": 2,
        }
        assert explain("private/inaccessible") == {
            "ignored": True,
            "matched_path_hex": b"private".hex(),
            "rule_path": ".yeokchamignore",
            "rule_line": 2,
        }
        assert explain(".git/config")["rule_line"] is None
        assert explain(".git/config")["ignored"]
        assert not explain("new")["ignored"]
        assert explain("new", "--directory-if-missing")["rule_line"] == 3
        assert store.workspace(SPACE) == before


def test_managed_save_prunes_excluded_parents_and_keeps_old_history(tmp_path):
    with attached(tmp_path, store_type=ManagedCaptureStore) as (
        store,
        path,
        work,
        attachment,
    ):
        store.register_managed(SPACE)
        before = work / "prior.tmp"
        before.write_bytes(b"historical bytes")
        initial = store.reconcile_managed(SPACE).last_capture
        rules = work / ".yeokchamignore"
        rules.write_bytes(
            b"*.tmp\n!keep.tmp\n/private/\n!private/child\n"
            b"/selected/\n!/selected/\nselected/*\n!selected/child\n"
            b"**/build/[a-c]?.o\n!/.git\n"
        )
        for name in ("private", "selected", "build", "deep/build", ".git", "nested"):
            (work / name).mkdir(parents=True)
        for name in (
            "keep.tmp",
            "private/child",
            "selected/child",
            "selected/other",
            "build/a1.o",
            "deep/build/c2.o",
            ".git/config",
            "nested/lost.tmp",
        ):
            (work / name).write_bytes(os.fsencode(name))
        (work / "nested" / ".yeokchamignore").write_bytes(b"!lost.tmp\n")
        # The ignored subtree is not opened, even when it holds a special file.
        os.mkfifo(work / "private" / "fifo")
        saved = store.reconcile_managed(SPACE)
        assert saved.failure is None
        followup = saved.last_capture
        with ManagedCaptureReader.open(path, REPO) as reader:
            tree = reader.read_snapshot(followup.identity, max_file_bytes=200)
            assert set(tree) == {
                (b".yeokchamignore",),
                (b"keep.tmp",),
                (b"selected",),
                (b"selected", b"child"),
                (b"build",),
                (b"deep",),
                (b"deep", b"build"),
                (b"nested",),
                (b"nested", b".yeokchamignore"),
                (b"nested", b"lost.tmp"),
            }
            assert (
                reader.read_snapshot(initial.identity, max_file_bytes=100)[
                    (b"prior.tmp",)
                ].data
                == b"historical bytes"
            )

        before.write_bytes(b"new ignored bytes")
        assert store.reconcile_managed(SPACE).last_capture == followup
        with pytest.raises(StoreError, match="IgnoreUnsupported"):
            target = SimpleNamespace(
                capture=initial.identity, snapshot=initial.snapshot
            )
            stage(store, path, work, attachment, target)
        assert before.read_bytes() == b"new ignored bytes"

        destination = tmp_path / "exact-export"
        args = (SPACE.hex(), "--key", "with-ignore")
        planned = json.loads(
            subprocess.check_output(
                command(
                    path,
                    "copy-out-plan",
                    *args,
                    "--save",
                    str(followup.identity.sequence),
                    "--destination",
                    str(destination),
                ),
                timeout=60,
            )
        )
        copied = json.loads(
            subprocess.check_output(
                command(path, "copy-out", *args, "--plan", planned["plan"]),
                timeout=60,
            )
        )
        assert copied["status"] == "Done"
        assert (destination / ".yeokchamignore").read_bytes() == rules.read_bytes()
        assert (destination / "keep.tmp").read_bytes() == b"keep.tmp"
        assert not (destination / "prior.tmp").exists()
        assert not (destination / "private").exists()

        rules.write_bytes(b"# invalid follows\n[z-a]\n")
        blocked = store.reconcile_managed(SPACE)
        assert blocked.last_capture == followup
        assert blocked.failure[0] == "IgnoreUnsupported"
        assert ".yeokchamignore:2:" in blocked.failure[1]


@pytest.mark.parametrize(
    "cut", (None, "restore-action-before-rename", "restore-action-renamed")
)
def test_fixed_active_scope_preserves_ignored_native_entries_and_finishes(
    tmp_path, cut
):
    with attached(tmp_path, store_type=ReboundRestoreStore) as (
        store,
        path,
        work,
        attachment,
    ):
        rules = work / ".yeokchamignore"
        body = b"*.tmp\n/private/\n"
        rules.write_bytes(body)
        directory = work / "included"
        directory.mkdir()
        live = directory / "tracked"
        live.write_bytes(b"target")
        target = store.save_attached(SPACE, b"target")
        live.write_bytes(b"current")
        preserved = directory / "foreign.tmp"
        preserved.write_bytes(b"foreign")
        (work / "private").mkdir()
        pipe = work / "private" / "unreadable-metadata"
        os.mkfifo(pipe)
        store.save_attached(SPACE, b"current")
        original = {
            entry: entry.lstat().st_ino for entry in (directory, preserved, pipe, rules)
        }

        restore = stage(store, path, work, attachment, target)
        assert len(restore.staged.actions) == 1
        restore.prepare()
        restore.begin()
        if cut:
            child = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    """
import os
import signal
import sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.managed_rebind import ReboundRestoreStore
path, repo, space, key, cut = sys.argv[1:]
with ReboundRestoreStore.open(Path(path), RepositoryId.from_hex(repo)) as store:
    def interrupt(event):
        if event == cut:
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata._event = interrupt
    store.apply_next(WorkspaceId.from_hex(space), key=bytes.fromhex(key), expected_serial=2)
""",
                    str(path),
                    REPO.hex(),
                    SPACE.hex(),
                    restore.key.hex(),
                    cut,
                ],
                capture_output=True,
                check=False,
                timeout=40,
            )
            assert child.returncode == -signal.SIGKILL, child.stderr
            assert live.read_bytes() == (
                b"target" if cut == "restore-action-renamed" else b"current"
            )
        applied = restore.apply(2)
        assert applied.pair is not None
        serial = applied.operation.progress.serial
        assert restore.materialize(serial).operation.progress.serial == serial + 1
        restore.commit(serial + 1)
        done = restore.complete(serial + 2)
        assert done.operation.progress.phase is OperationPhase.COMPLETED
        assert live.read_bytes() == b"target"
        assert preserved.read_bytes() == b"foreign"
        assert rules.read_bytes() == body
        assert stat.S_ISFIFO(pipe.lstat().st_mode)
        assert {entry: entry.lstat().st_ino for entry in original} == original


def test_fixed_active_scope_refuses_directory_moves_and_late_rule_changes(tmp_path):
    with attached(tmp_path, store_type=ReboundRestoreStore) as (
        store,
        path,
        work,
        attachment,
    ):
        rules = work / ".yeokchamignore"
        body = b"*.tmp\n"
        rules.write_bytes(body)
        live = work / "tracked"
        live.write_bytes(b"target")
        target = store.save_attached(SPACE, b"target")
        live.write_bytes(b"current")
        extra = work / "other"
        extra.mkdir()
        ignored = extra / "private.tmp"
        ignored.write_bytes(b"never moved")
        nested_rules = extra / ".yeokchamignore"
        nested_rules.write_bytes(b"*.nested\n")
        with pytest.raises(StoreError, match="retained restore rules changed"):
            stage(store, path, work, attachment, target, b"unsafe")
        assert nested_rules.read_bytes() == b"*.nested\n"
        nested_rules.unlink()
        with pytest.raises(
            ContentError, match="directory contains ignored native entries"
        ):
            stage(store, path, work, attachment, target, b"unsafe")
        assert ignored.read_bytes() == b"never moved"
        ignored.unlink()
        extra.rmdir()
        store.save_attached(SPACE, b"current")
        restore = stage(store, path, work, attachment, target, b"safe")
        restore.prepare()
        restore.begin()

        def introduce_rule(event):
            if event == "restore-action-before-rename":
                rules.write_bytes(body + b"tracked\n")

        store._metadata._event = introduce_rule
        paused = restore.apply(2)
        assert paused.pair is None
        assert paused.operation.progress.phase is OperationPhase.PAUSED
        assert live.read_bytes() == b"current"
        assert rules.read_bytes() == body + b"tracked\n"


def test_changed_ignore_program_with_same_working_scope_resumes_exchange(tmp_path):
    with attached(tmp_path, store_type=ReboundRestoreStore) as (
        store,
        path,
        work,
        attachment,
    ):
        rules = work / ".yeokchamignore"
        target_rules = b"*.tmp\n/private/\n"
        edited_rules = b"*.tmp\r\n/private/\r\n/future-cache/\r\n"
        rules.write_bytes(target_rules)
        tracked = work / "tracked"
        tracked.write_bytes(b"target")
        target = store.save_attached(SPACE, b"target")
        hidden = work / "secret.tmp"
        hidden.write_bytes(b"unselected content")
        identity = hidden.stat().st_ino
        tracked.write_bytes(b"working bytes")
        rules.write_bytes(edited_rules + b"tracked\n")
        with pytest.raises(StoreError, match="retained restore rules changed"):
            stage(store, path, work, attachment, target, b"changed-visibility")
        assert tracked.read_bytes() == b"working bytes"
        rules.write_bytes(edited_rules)
        store.save_attached(SPACE, b"different-rule-bytes")
        planned = stage(store, path, work, attachment, target)
        assert len(planned.staged.actions) == 2
        planned.prepare()
        planned.begin()
        worker = """
import os, signal, sys
from pathlib import Path
from yeokcham.identities import RepositoryId, WorkspaceId
from yeokcham.managed_rebind import ReboundRestoreStore
path, repo, space, key = sys.argv[1:]
with ReboundRestoreStore.open(Path(path), RepositoryId.from_hex(repo)) as store:
    def fault(event):
        if event == "restore-action-renamed":
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata.fault = fault
    store.apply_next(WorkspaceId.from_hex(space), key=bytes.fromhex(key), expected_serial=2)
"""
        killed = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                worker,
                str(path),
                REPO.hex(),
                SPACE.hex(),
                planned.key.hex(),
            ],
            capture_output=True,
            check=False,
            timeout=30,
        )
        assert killed.returncode == -signal.SIGKILL, killed.stderr
        assert rules.read_bytes() == target_rules
        assert tracked.read_bytes() == b"working bytes"
        assert (planned.slots / "0").read_bytes() == edited_rules
        assert planned.apply(2).pair is not None
        assert planned.apply(3).pair is not None
        planned.materialize(4)
        planned.commit(5)
        assert planned.complete(6).operation.progress.phase is OperationPhase.COMPLETED
        assert tracked.read_bytes() == b"target"
        assert rules.read_bytes() == target_rules
        assert (
            hidden.stat().st_ino == identity
            and hidden.read_bytes() == b"unselected content"
        )
        assert (planned.slots / "0").read_bytes() == edited_rules
        assert (planned.slots / "1").read_bytes() == b"working bytes"


def test_restore_hides_retained_working_leaf_without_moving_it(tmp_path):
    with attached(tmp_path, store_type=ReboundRestoreStore) as (
        store,
        path,
        work,
        attachment,
    ):
        rule = work / ".yeokchamignore"
        tracked = work / "tracked"
        hidden = work / "later.tmp"
        rule.write_bytes(b"*.log\n*.tmp\n")
        tracked.write_bytes(b"target")
        target = store.save_attached(SPACE, b"target")
        rule.write_bytes(b"*.log\n")
        tracked.write_bytes(b"working")
        hidden.write_bytes(b"preserved unsaved leaf")
        inode = hidden.stat().st_ino
        planned = stage(store, path, work, attachment, target)
        assert len(planned.staged.actions) == 2
        assert (
            planned.objects("working")[(b"later.tmp",)].data
            == b"preserved unsaved leaf"
        )
        planned.prepare()
        serial = planned.apply_all()
        planned.materialize(serial)
        planned.commit(serial + 1)
        assert (
            planned.complete(serial + 2).operation.progress.phase
            is OperationPhase.COMPLETED
        )
        assert tracked.read_bytes() == b"target"
        assert hidden.stat().st_ino == inode
        assert hidden.read_bytes() == b"preserved unsaved leaf"
        assert store.save_attached(SPACE, b"still-exact").snapshot == target.snapshot


@pytest.mark.parametrize("prior", [b"*.log\n", b"# inert rules\n"])
def test_restore_hides_directory_without_moving_any_member(tmp_path, prior):
    with attached(tmp_path, store_type=ReboundRestoreStore) as (
        store,
        path,
        work,
        attachment,
    ):
        rule = work / ".yeokchamignore"
        rule.write_bytes(b"*.log\n/.aaa/\n")
        target = store.save_attached(SPACE, b"target")
        rule.write_bytes(prior)
        hidden = work / ".aaa"
        nested = hidden / "nested"
        nested.mkdir(parents=True)
        tracked = nested / "work"
        ignored = nested / "private.log"
        tracked.write_bytes(b"working bytes")
        ignored.write_bytes(b"out of scope")
        inodes = tuple(p.stat().st_ino for p in (hidden, nested, tracked, ignored))
        store.save_attached(SPACE, b"working")
        planned = stage(store, path, work, attachment, target)
        assert len(planned.staged.actions) == 1
        assert (
            planned.objects("working")[(b".aaa", b"nested", b"work")].data
            == b"working bytes"
        )
        planned.prepare()
        serial = planned.apply_all()
        planned.materialize(serial)
        planned.commit(serial + 1)
        assert (
            planned.complete(serial + 2).operation.progress.phase
            is OperationPhase.COMPLETED
        )
        assert (
            tuple(p.stat().st_ino for p in (hidden, nested, tracked, ignored)) == inodes
        )
        assert tracked.read_bytes() == b"working bytes"
        assert ignored.read_bytes() == b"out of scope"
        assert store.save_attached(SPACE, b"filtered").snapshot == target.snapshot


@pytest.mark.parametrize("target_rules", [b"*.log\n", b"# inert rules\n"])
def test_restore_reveals_a_directory_only_when_its_native_name_is_absent(
    tmp_path, target_rules
):
    with attached(tmp_path, store_type=ReboundRestoreStore) as (
        store,
        path,
        work,
        attachment,
    ):
        rule = work / ".yeokchamignore"
        rule.write_bytes(target_rules)
        folder = work / ".aaa"
        member = folder / "f"
        folder.mkdir()
        member.write_bytes(b"target bytes")
        target = store.save_attached(SPACE, b"target")
        rule.write_bytes(b"*.log\n/.aaa/\n")
        member.write_bytes(b"unselected bytes")
        store.save_attached(SPACE, b"working")
        with pytest.raises(StoreError, match="changed visibility of an ignored entry"):
            stage(store, path, work, attachment, target)
        assert member.read_bytes() == b"unselected bytes"
        member.unlink()
        folder.rmdir()
        planned = stage(store, path, work, attachment, target)
        assert len(planned.staged.actions) == 2
        planned.prepare()
        serial = planned.apply_all()
        planned.materialize(serial)
        planned.commit(serial + 1)
        assert (
            planned.complete(serial + 2).operation.progress.phase
            is OperationPhase.COMPLETED
        )
        assert member.read_bytes() == b"target bytes"
        assert store.save_attached(SPACE, b"visible").snapshot == target.snapshot


@pytest.mark.parametrize("preexisting", [True, False])
def test_restore_reveals_a_target_leaf_only_into_an_absent_path(tmp_path, preexisting):
    with attached(tmp_path, store_type=ReboundRestoreStore) as (
        store,
        path,
        work,
        attachment,
    ):
        rule = work / ".yeokchamignore"
        target_rules = b"*.log\n"
        working_rules = target_rules + b"/.a*\n"
        leaf = work / ".aaa"
        rule.write_bytes(target_rules)
        leaf.write_bytes(b"target content")
        target = store.save_attached(SPACE, b"target")
        rule.write_bytes(working_rules)
        if preexisting:
            leaf.write_bytes(b"unselected content")
        else:
            leaf.unlink()
        store.save_attached(SPACE, b"working")

        if preexisting:
            inode = leaf.stat().st_ino
            with pytest.raises(
                StoreError, match="changed visibility of an ignored entry"
            ):
                stage(store, path, work, attachment, target)
            assert leaf.stat().st_ino == inode
            assert leaf.read_bytes() == b"unselected content"
            assert rule.read_bytes() == working_rules
            return

        planned = stage(store, path, work, attachment, target)
        assert len(planned.staged.actions) == 2
        planned.prepare()
        planned.begin()
        late = work / ".added"

        def appear(event):
            if event == "restore-action-before-rename":
                late.write_bytes(b"new ignored work")

        store._metadata.fault = appear
        paused = planned.apply(2)
        store._metadata.fault = None
        assert paused.pair is None
        assert rule.read_bytes() == working_rules
        assert not leaf.exists()
        assert late.read_bytes() == b"new ignored work"
        late.unlink()
        resumed = store.resume_applying(
            SPACE, key=planned.key, expected_serial=paused.operation.progress.serial
        )
        serial = resumed.progress.serial
        for index, _ in enumerate(planned.staged.actions):
            applied = planned.apply(serial)
            assert applied.pair is not None
            serial = applied.operation.progress.serial
            if index == 0:
                assert rule.read_bytes() == target_rules
                assert not leaf.exists()
        planned.materialize(serial)
        planned.commit(serial + 1)
        assert (
            planned.complete(serial + 2).operation.progress.phase
            is OperationPhase.COMPLETED
        )
        assert leaf.read_bytes() == b"target content"
        assert rule.read_bytes() == target_rules
        assert store.save_attached(SPACE, b"still-exact").snapshot == target.snapshot


def test_restore_refuses_to_reveal_private_work_between_rule_exchanges(tmp_path):
    with attached(tmp_path, store_type=ReboundRestoreStore) as (
        store,
        path,
        work,
        attachment,
    ):
        folder = work / "nested"
        folder.mkdir()
        outer = work / ".yeokchamignore"
        inner = folder / ".yeokchamignore"
        outer.write_bytes(b"/future-cache/\n")
        inner.write_bytes(b"*.tmp\n*.future\n")
        private = folder / "secret.tmp"
        private.write_bytes(b"hidden under both complete rule programs")
        inode = private.stat().st_ino
        target = store.save_attached(SPACE, b"target")
        outer.write_bytes(b"*.tmp\n")
        inner.write_bytes(b"*.future\n")
        store.save_attached(SPACE, b"working")
        with pytest.raises(
            ContentError, match="changed visibility of an ignored entry"
        ):
            stage(store, path, work, attachment, target)
        assert outer.read_bytes() == b"*.tmp\n"
        assert inner.read_bytes() == b"*.future\n"
        assert private.stat().st_ino == inode
        assert private.read_bytes() == b"hidden under both complete rule programs"


def test_retained_nested_rules_allow_visible_additions_and_removals(tmp_path):
    with attached(tmp_path, store_type=ReboundRestoreStore) as (
        store,
        path,
        work,
        attachment,
    ):
        folder = work / "nested"
        folder.mkdir()
        rule = folder / ".yeokchamignore"
        rule.write_bytes(b"*.tmp\n")
        protected = folder / "private.tmp"
        protected.write_bytes(b"outside the restore")
        inode = protected.stat().st_ino
        installed, removed = folder / "installed", folder / "removed"
        installed.write_bytes(b"chosen")
        target = store.save_attached(SPACE, b"target")
        installed.unlink()
        removed.write_bytes(b"retain this")
        store.save_attached(SPACE, b"current")
        restore = stage(store, path, work, attachment, target)
        assert len(restore.staged.actions) == 2
        restore.prepare()
        serial = restore.apply_all()
        restore.materialize(serial)
        restore.commit(serial + 1)
        done = restore.complete(serial + 2)
        assert done.operation.progress.phase is OperationPhase.COMPLETED
        assert installed.read_bytes() == b"chosen"
        assert not removed.exists()
        assert (protected.stat().st_ino, protected.read_bytes()) == (
            inode,
            b"outside the restore",
        )
        assert rule.read_bytes() == b"*.tmp\n"


@pytest.mark.parametrize("mode", ("keep-current", "restore-safety"))
def test_explicit_recovery_from_partial_restore_with_fixed_rules(tmp_path, mode):
    with attached(tmp_path, store_type=ReboundRestoreStore) as (
        store,
        path,
        work,
        attachment,
    ):
        rules = work / ".yeokchamignore"
        body = b"*.tmp\n"
        rules.write_bytes(body)
        for name in ("first", "second"):
            (work / name).write_bytes(b"target")
        target = store.save_attached(SPACE, b"target")
        for name in ("first", "second"):
            (work / name).write_bytes(b"current")
        store.save_attached(SPACE, b"current")
        ignored = work / "foreign.tmp"
        ignored.write_bytes(b"preserved")
        inode = ignored.stat().st_ino
        restore = stage(store, path, work, attachment, target, b"restore")
        restore.prepare()
        restore.begin()
        assert restore.apply(2).pair is not None

        def introduce_rule(event):
            if event == "restore-action-before-rename":
                rules.write_bytes(body + b"second\n")

        store._metadata._event = introduce_rule
        paused = restore.apply(3)
        assert paused.pair is None
        assert paused.operation.progress.phase is OperationPhase.PAUSED

        def run(*arguments, rc=0):
            args = [
                sys.executable,
                "-B",
                "-m",
                "yeokcham",
                "--profile",
                "managed-rebind-restore",
                "--store",
                str(path),
                "--repository",
                REPO.hex(),
                *arguments,
            ]
            result = subprocess.run(args, capture_output=True, check=False, timeout=60)
            assert result.returncode == rc, (result.stdout, result.stderr)
            return json.loads(result.stdout or result.stderr)

        original = (SPACE.hex(), "--key", "restore", "--serial", "4")
        rejected = run("restore-recovery-plan", *original, "--mode", mode, rc=1)
        assert "retained restore rules changed" in rejected["error"]
        rules.write_bytes(body)
        plan = run("restore-recovery-plan", *original, "--mode", mode)
        request = ("restore-recover", *original, "--confirm", plan["confirm"])
        done = run(*request)
        assert done["status"] == "Done"
        assert run(*request) == done
        expected = b"current" if mode == "restore-safety" else b"target"
        assert (work / "first").read_bytes() == expected
        assert (work / "second").read_bytes() == b"current"
        assert (ignored.read_bytes(), ignored.stat().st_ino) == (b"preserved", inode)


@pytest.mark.parametrize("late_ignored", (False, True))
def test_directory_actions_under_retained_rules_require_complete_native_images(
    tmp_path, late_ignored
):
    with attached(tmp_path, store_type=ReboundRestoreStore) as (
        store,
        path,
        work,
        attachment,
    ):
        (work / ".yeokchamignore").write_bytes(b"*.tmp\n")
        outside = work / "outside.tmp"
        outside.write_bytes(b"outside the action")
        outside_inode = outside.stat().st_ino
        added, retired = work / "install", work / "retire"
        added.mkdir()
        (added / "file").write_bytes(b"target directory")
        target = store.save_attached(SPACE, b"target")
        (added / "file").unlink()
        added.rmdir()
        retired.mkdir()
        (retired / "file").write_bytes(b"working directory")
        store.save_attached(SPACE, b"current")
        restore = stage(store, path, work, attachment, target)
        restore.prepare()
        restore.begin()
        assert restore.apply(2).pair is not None
        original = retired.stat().st_ino

        if late_ignored:

            def change(event):
                if event == "restore-action-before-rename":
                    (retired / "late.tmp").write_bytes(b"late ignored bytes")

            store._metadata._event = change
        result = restore.apply(3)
        if late_ignored:
            assert result.pair is None
            assert result.operation.progress.phase is OperationPhase.PAUSED
            assert retired.stat().st_ino == original
            assert (retired / "late.tmp").read_bytes() == b"late ignored bytes"
        else:
            assert result.pair is not None
            serial = result.operation.progress.serial
            restore.materialize(serial)
            restore.commit(serial + 1)
            assert (
                restore.complete(serial + 2).operation.progress.phase
                is OperationPhase.COMPLETED
            )
            assert not retired.exists()
            assert (restore.slots / "1").stat().st_ino == original
        assert (added / "file").read_bytes() == b"target directory"
        assert (outside.stat().st_ino, outside.read_bytes()) == (
            outside_inode,
            b"outside the action",
        )
