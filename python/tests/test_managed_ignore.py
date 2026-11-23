"""Exercise byte-wise ignore rules through the managed Save boundary."""

import json
import os
import subprocess
from types import SimpleNamespace

import pytest
from test_managed_service import command
from test_restore_executor_qualification import REPO, SPACE, attached, stage
from yeokcham.ignore_rules import IgnoreBudget, parse_rules, winner
from yeokcham.managed_capture import ManagedCaptureReader, ManagedCaptureStore
from yeokcham.object_files import StoreError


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
