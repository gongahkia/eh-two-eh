"""Independent assertions for the disposable persistent-attachment reference."""

import json
import os
import select
import sys
import tempfile
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from attachment_probe import (
    BOOT,
    EMPTY,
    INTENT_DOMAIN,
    LOCATOR,
    META,
    REPO,
    SPACE,
    TOKEN,
    bound,
    key,
    root_admission,
    write_marker,
)
from fresh_v2_probe import Refusal
from native_probe import Native, guard_root, opened
from operation_vectors import wire


def red(base, library, handle):
    """A matching marker at a new inode defeated the earlier reference."""
    import hashlib

    native = Native(library)
    with tempfile.TemporaryDirectory(dir=base) as directory:
        parent = Path(directory)
        root = parent / "live"
        root.mkdir()
        with bound(parent, native, handle, BOOT) as (_, ancestry), opened(root) as fd:
            native_root = key(handle, fd, BOOT)
        intent = wire(
            [11, 1, REPO, SPACE, TOKEN, ancestry, b"live", native_root, EMPTY]
        )
        ident = hashlib.sha256(INTENT_DOMAIN + intent).digest()
        marker_bytes = wire([10, 1, REPO, SPACE, TOKEN, ident])
        write_marker(root, marker_bytes)
        assert root_admission(root, native, handle, (intent, marker_bytes)) == ident
        original = root / META / LOCATOR
        inode = original.stat().st_ino
        original.rename(root / META / "old")
        original.write_bytes(marker_bytes)
        original.chmod(0o400)
        assert original.stat().st_ino != inode
        try:
            root_admission(root, native, handle, (intent, marker_bytes))
        except Refusal:
            return
        raise AssertionError("matching marker bytes at a different inode were admitted")


def exercise(base, library, handle):
    from persistent_attachment_reference import (
        Current,
        Fixture,
        Refused,
        Result,
        canonical_vectors,
        inspect,
        observe,
        raw,
        sql_negatives,
    )

    faults = (
        ("before-claim", Current.MISSING, False, False),
        ("claim-committed", Current.PENDING, False, False),
        ("stage-created", Current.INCOMPLETE, True, False),
        ("marker-created", Current.INCOMPLETE, True, False),
        ("stage-synced", Current.INCOMPLETE, True, False),
        ("before-publication", Current.PENDING, True, False),
        ("published", Current.INSTALLED, False, True),
        ("sync-error", Current.UNCERTAIN, False, True),
        ("parents-synced", Current.INSTALLED, False, True),
        ("activation-rollback", Current.INSTALLED, False, True),
        ("activation-committed", Current.ACTIVE, False, True),
    )
    counts = {}
    canonical_vectors()
    with tempfile.TemporaryDirectory(dir=base) as sandbox:
        scratch = Path(sandbox)
        fixture = Fixture(scratch, library, handle)
        counts["sql_negative"] = sql_negatives(fixture)
        for index, (boundary, outcome, stage, live) in enumerate(faults):
            job = fixture.job(f"fault{index}")
            proc = job.run(boundary)
            assert proc.returncode == (74 if boundary == "sync-error" else 73), (
                proc.stderr
            )
            with closing(raw(job.store)) as db:
                assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                assert db.execute("PRAGMA foreign_key_check").fetchall() == []
                assert db.execute(
                    "SELECT count(*) FROM attachment_claim"
                ).fetchone() == (int(outcome != Current.MISSING),)
                assert db.execute(
                    "SELECT count(*) FROM attachment_active"
                ).fetchone() == (int(outcome == Current.ACTIVE),)
            assert job.stage.exists() == stage and job.live.exists() == live
            if live:
                assert list(job.live.iterdir()) == [job.live / META]
            diagnosed = inspect(job, uncertain=boundary == "sync-error")
            assert isinstance(diagnosed, Result) and diagnosed.current == outcome, (
                boundary,
                diagnosed,
            )
            if outcome == Current.INCOMPLETE:
                assert job.run("retry").returncode == 75
                assert job.stage.exists()
            else:
                assert job.run("retry").returncode == 0
                assert inspect(job).current == Current.ACTIVE
        counts["faults"] = len(faults)

        job = fixture.job("observer")
        assert job.run("normal").returncode == 0
        # independently build ordinary data and use the unmodified observer
        # on a separate plain fixture for the canonical expected State.
        from yeokcham.observation import ObservationRefused, observe_directory

        ordinary = scratch / "ordinary"
        ordinary.mkdir()
        (ordinary / "dot.name").write_bytes(b"exact\x00bytes")
        (job.live / "dot.name").write_bytes(b"exact\x00bytes")
        with observe_directory(os.fsencode(ordinary)) as expected:
            expected_state = expected.snapshot
        with observe_directory(os.fsencode(job.live)) as detached:
            assert isinstance(detached, ObservationRefused) and detached.code == "Scope"
        assert observe(job) == expected_state
        meta = job.live / META
        marker_path = meta / LOCATOR
        exact = marker_path.read_bytes()
        held = scratch / "held-marker"
        marker_path.rename(held)
        try:
            with_refusal(lambda: observe(job), Refused)
            marker_path.write_bytes(exact)
            marker_path.chmod(0o400)
            with_refusal(lambda: observe(job), Refused)
            assert marker_path.read_bytes() == held.read_bytes()
        finally:
            if marker_path.exists():
                marker_path.rename(scratch / "copied-marker")
            held.rename(marker_path)
        extra = meta / "new"
        extra.write_bytes(b"untouched")
        with_refusal(lambda: observe(job), Refused)
        extra.rename(scratch / "metadata-extra")
        reserved = job.live / ".yeokcham"
        reserved.mkdir()
        with_refusal(lambda: observe(job), Refused)
        reserved.rename(scratch / "reserved")
        foreign = fixture.job("foreign")
        assert foreign.run("normal").returncode == 0
        other_marker = foreign.live / META / LOCATOR
        original = (job.live / META / LOCATOR).read_bytes()
        marker_path.chmod(0o600)
        marker_path.write_bytes(other_marker.read_bytes())
        marker_path.chmod(0o400)
        with_refusal(lambda: observe(job), Refused)
        marker_path.chmod(0o600)
        marker_path.write_bytes(original)
        marker_path.chmod(0o400)

        held_metadata = scratch / "held-metadata"
        meta.rename(held_metadata)
        meta.mkdir(mode=0o700)
        held_entry = held_metadata / LOCATOR
        held_entry.rename(marker_path)
        with_refusal(lambda: observe(job), Refused)
        marker_path.rename(held_entry)
        meta.rename(scratch / "copied-metadata")
        held_metadata.rename(meta)
        marker_path.rename(held)
        marker_path.symlink_to(held)
        with_refusal(lambda: observe(job), Refused)
        marker_path.rename(scratch / "marker-link")
        held.rename(marker_path)

        def edit_middle():
            marker_path.chmod(0o600)
            marker_path.write_bytes(b"changed during scan")
            marker_path.chmod(0o400)

        with_refusal(lambda: observe(job, between=edit_middle), Refused)
        assert marker_path.read_bytes() == b"changed during scan"
        counts["observer_checks"] = 11

        for kind in (
            "root-moved",
            "parent-moved",
            "copied-root",
            "external",
            "empty",
            "boot",
            "mount",
            "symlink",
            "handle-denied",
        ):
            job = fixture.job(kind)
            assert job.run("published").returncode == 73
            if kind == "root-moved":
                job.live.rename(job.parent / "moved")
                expected = Current.LOCATION
            elif kind == "parent-moved":
                job.parent.rename(job.parent.with_name("relocated"))
                expected = Current.LOCATION
            elif kind == "copied-root":
                owned = job.parent / "real"
                job.live.rename(owned)
                job.live.mkdir()
                write_marker(job.live, (owned / META / LOCATOR).read_bytes())
                expected = Current.FOREIGN
            elif kind == "external":
                (job.live / "foreign.txt").write_bytes(b"keep")
                expected = Current.FOREIGN
            elif kind == "empty":
                job.live.rename(job.parent / "moved")
                job.live.mkdir()
                expected = Current.FOREIGN
            elif kind == "symlink":
                moved = job.parent / "moved"
                job.live.rename(moved)
                job.live.symlink_to(moved, target_is_directory=True)
                expected = Current.FOREIGN
            else:
                expected = Current.RECOVERY
            actual = inspect(
                job,
                mismatch=kind if kind in ("boot", "mount", "handle-denied") else None,
            )
            assert actual.current == expected, (kind, actual)
            if kind not in ("boot", "mount", "handle-denied"):
                assert job.run("retry").returncode == 75
            if kind == "external":
                assert (job.live / "foreign.txt").read_bytes() == b"keep"
        occupied = fixture.job("already-empty")
        occupied.live.mkdir()
        assert occupied.run("normal").returncode == 75
        assert occupied.live.is_dir() and not occupied.stage.exists()
        assert inspect(occupied).current == Current.MISSING
        inside = foreign.live / "inside"
        inside.mkdir(mode=0o700)
        nested = replace(fixture.job("nested"), parent=inside)
        assert nested.run("normal").returncode == 75 and not nested.live.exists()
        aliased = fixture.job("stage-as-destination")
        aliased = replace(aliased, parent=aliased.staging)
        assert aliased.run("normal").returncode == 75 and not aliased.live.exists()
        counts["placement_checks"] = 12

        for reverse in (False, True):
            for shared_store in (False, True):
                first, second = fixture.pair(
                    f"race-{reverse}-{shared_store}", shared_store
                )
                winner, loser = (second, first) if reverse else (first, second)
                with winner.child("wait") as a:
                    ready(a)
                    if shared_store:
                        assert loser.run("wait").returncode == 75
                        a.stdin.write(b"go\n")
                        a.stdin.flush()
                        assert a.wait(timeout=20) == 0
                        assert inspect(winner).current == Current.ACTIVE
                        assert inspect(loser).current == Current.MISSING
                        continue
                    with loser.child("wait") as b:
                        ready(b)
                        a.stdin.write(b"go\n")
                        a.stdin.flush()
                        assert a.wait(timeout=20) == 0
                        b.stdin.write(b"go\n")
                        b.stdin.flush()
                        assert b.wait(timeout=20) == 75
                assert inspect(winner).current == Current.ACTIVE
                assert (
                    inspect(loser).current == Current.FOREIGN and loser.stage.exists()
                )
        counts["race_checks"] = 4

        owner, other = fixture.same_space("space-race")
        with owner.child("wait") as first:
            ready(first)
            assert other.run("normal").returncode == 75
            fixture.unrelated_save(owner)
            first.stdin.write(b"go\n")
            first.stdin.flush()
            assert first.wait(timeout=20) == 0
        assert inspect(owner).current == Current.ACTIVE
        assert owner.run("wrong-token").returncode == 75
        assert owner.run("wrong-key").returncode == 75
        assert other.run("normal").returncode == 75
        fixture.history_unchanged(owner)
        counts["space_checks"] = 6

        raw_leaf = replace(fixture.job("raw-leaf"), leaf=b"name-\xff")
        assert raw_leaf.run("normal").returncode == 0
        assert inspect(raw_leaf).current == Current.ACTIVE
        with closing(raw(raw_leaf.store)) as db:
            assert db.execute("SELECT leaf FROM attachment_claim").fetchone() == (
                b"name-\xff",
            )
        from yeokcham.detached_store import DetachedStore
        from yeokcham.identities import RepositoryId
        from yeokcham.object_files import StoreError

        file = raw_leaf.store / "metadata.sqlite3"
        original_db = file.read_bytes()
        with_refusal(
            lambda: DetachedStore.open(raw_leaf.store, RepositoryId(REPO)), StoreError
        )
        assert file.read_bytes() == original_db
        counts["profile_checks"] = 2

        job = fixture.job("foreign-target-race")
        with job.child("wait") as child:
            ready(child)
            job.live.mkdir()
            (job.live / "foreign").write_bytes(b"foreign")
            child.stdin.write(b"go\n")
            child.stdin.flush()
            assert child.wait(timeout=20) == 75
        assert (job.live / "foreign").read_bytes() == b"foreign"
        assert job.stage.exists()
        job = fixture.job("parent-race")
        with job.child("precheck-wait") as child:
            ready(child)
            moved = job.parent.with_name("during-publication")
            job.parent.rename(moved)
            job.parent.mkdir()
            child.stdin.write(b"go\n")
            child.stdin.flush()
            assert child.wait(timeout=20) == 75
        assert (moved / job.live.name / META / LOCATOR).exists()
        assert not job.live.exists()
        assert inspect(job).current == Current.LOCATION
        job = fixture.job("before-activation-race")
        with job.child("before-activation-wait") as child:
            ready(child)
            (job.live / "unexpected").write_bytes(b"retain")
            child.stdin.write(b"go\n")
            child.stdin.flush()
            assert child.wait(timeout=20) == 75
        assert (job.live / "unexpected").read_bytes() == b"retain"
        with closing(raw(job.store)) as db:
            assert db.execute("SELECT count(*) FROM attachment_active").fetchone() == (
                0,
            )
        assert inspect(job).current == Current.FOREIGN
        counts["external_races"] = 3

    print(json.dumps(counts, sort_keys=True))


def with_refusal(fn, exc):
    try:
        fn()
    except exc:
        return
    raise AssertionError("unexpected observation admission")


def ready(child):
    assert select.select([child.stdout], [], [], 15)[0], "worker never reached barrier"
    line = child.stdout.readline()
    assert line == b"ready\n", (
        line,
        child.stderr.read() if child.poll() is not None else "",
    )


def main():
    mode, base, library, handle = sys.argv[1:5]
    fixture_root = guard_root(Path(base))
    (red if mode == "red" else exercise)(fixture_root, Path(library), Path(handle))


if __name__ == "__main__":
    main()
