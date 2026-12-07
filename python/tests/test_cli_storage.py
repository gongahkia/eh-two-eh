"""Exercise managed storage diagnostics, cleanup and archive dependencies."""

import argparse
import json
import sqlite3
from contextlib import closing

import pytest
from ed25519_fixture import external_signer
from test_cli_backup import create_options, recovery_options, signer
from test_contextual_cli import invoke, project, result
from test_public_projection import state as snapshot
from yeokcham import archive_limits, cli, cli_context, cli_storage, content
from yeokcham.archive_artifact import open_archive
from yeokcham.cli_backup import _readback
from yeokcham.governed_workflow_store import GovernedWorkflowStore
from yeokcham.identities import StoredObjectId


def test_storage_reports_near_full_and_rechecks_exact_unrooted_objects(
    tmp_path, monkeypatch
):
    work, _, state_home = project(tmp_path)
    initial = result(work, state_home, "init")
    monkeypatch.setenv("XDG_STATE_HOME", str(state_home))
    context = cli_context.discover(work)
    orphan, frames = snapshot({b"old": (content.Mode.REGULAR, b"unrooted draft")})
    with GovernedWorkflowStore.open(context.store, context.repository) as store:
        metadata = store._metadata
        with metadata._writer(context.space):
            metadata._publish(orphan, frames.get)

    def nearly_full(_filesystem):
        return 4096

    with monkeypatch.context() as small:
        small.setattr(cli_storage, "_free_bytes", nearly_full)
        report = cli_storage.inspect(
            argparse.Namespace(
                store=context.store,
                repository=context.repository,
                quarantine=None,
                purge_quarantined=None,
                limit=20,
                before=None,
                destination=tmp_path,
                scan=False,
                after_object=None,
            )
        )
        assert (
            report["available_bytes"] == report["destination_available_bytes"] == 4096
        )
    assert report["retained_saves"] == report["saves_without_active_receipt"] == 1
    assert report["object_scan"] is None
    sibling = result(work, state_home, "backup", "storage", "--destination", "../..")
    assert sibling["destination"] == str(tmp_path)
    assert sibling["destination_available_bytes"] is not None
    assert (
        (
            result(
                work,
                state_home,
                "backup",
                "storage",
                "--destination",
                str(tmp_path / "missing"),
            )["destination_available_bytes"]
        )
        is None
    )

    scanned = result(work, state_home, "backup", "storage", "--scan")
    unrooted = scanned["object_scan"]["unreachable"]
    ids = sorted(ref.hex() for ref in frames)
    assert unrooted["ids"] == ids
    assert unrooted["logical_bytes"] == sum(map(len, frames.values()))
    argument = ("backup", "storage", "--quarantine", *ids)
    assert set(result(work, state_home, *argument)["objects"]) == set(ids)
    assert result(work, state_home, *argument)["objects"] == []
    purge = ("backup", "storage", "--purge-quarantined", *ids)
    assert set(result(work, state_home, *purge)["objects"]) == set(ids)
    assert result(work, state_home, *purge)["objects"] == []
    assert result(work, state_home, "history")["reference"] == initial["reference"]

    protected = initial["state"]
    blocked = invoke(
        work, state_home, "backup", "storage", "--quarantine", protected, code=1
    )
    assert b"selected object is now retained" in blocked.stderr
    assert work.joinpath("story").read_text() == "first\n"


def test_pending_object_fences_managed_storage_cleanup(tmp_path, monkeypatch):
    work, _, state_home = project(tmp_path)
    result(work, state_home, "init")
    monkeypatch.setenv("XDG_STATE_HOME", str(state_home))
    context = cli_context.discover(work)
    pending, _ = snapshot({b"new": (content.Mode.REGULAR, b"not yet published")})

    def stop_after_pending(event):
        if event == "pending-committed":
            raise RuntimeError("committed pending")

    with GovernedWorkflowStore.open(context.store, context.repository) as store:
        metadata = store._metadata
        expected = metadata.workspace(context.space)
        metadata.fault = stop_after_pending
        with pytest.raises(RuntimeError, match="committed pending"):
            metadata.append_capture(
                context.space,
                pending,
                lambda _: None,
                expected=expected,
                key=b"pending",
            )

    report = result(work, state_home, "backup", "storage", "--scan")
    assert report["pending_saves"] == 1
    assert report["object_scan"] is None and "missing object" in report["scan_blocked"]
    candidate = StoredObjectId(pending.raw).hex()
    refused = invoke(
        work, state_home, "backup", "storage", "--quarantine", candidate, code=1
    )
    assert b"missing object" in refused.stderr


def test_backup_rotation_keeps_needed_base_and_old_artifacts(tmp_path, monkeypatch):
    work, _, state_home = project(tmp_path)
    result(work, state_home, "init")
    offline = tmp_path / "offline"
    offline.mkdir(mode=0o700)
    key = offline / "key"
    full, replacement = tmp_path / "base", tmp_path / "new"
    delta = tmp_path / "returning-drive" / "delta"
    with signer(tmp_path) as (socket, public):
        options = create_options(key, socket, public)[2:]
        base = result(
            work, state_home, "backup", "create", str(full), "--key", "full", *options
        )
        work.joinpath("story").write_text("kept after rotation\n")
        result(work, state_home, "save")
        base_flags = ("--base", str(full), "--base-manifest", base["manifest"])
        incremental = (
            "backup",
            "create",
            str(delta),
            "--key",
            "delta",
            *options,
            *base_flags,
        )
        invoke(work, state_home, *incremental, code=1)
        latest = result(
            work,
            state_home,
            "backup",
            "create",
            str(replacement),
            "--key",
            "new",
            *options,
        )
        rotate = (
            "backup",
            "retire",
            str(replacement),
            *recovery_options(latest, key),
            "--retire-manifest",
        )
        waiting = result(work, state_home, "backup", "storage")
        assert waiting["unfinished_backups"] == 1
        assert waiting["backup_requests"][1]["state"] == "Prepared"
        assert waiting["backup_requests"][1]["base_manifest"] == base["manifest"]
        blocked = invoke(work, state_home, *rotate, base["manifest"], code=1)
        assert b"request #1 still needs this full archive" in blocked.stderr
        assert (
            b"Complete the request and retire its incremental archive first."
            in blocked.stderr
        )
        delta.parent.mkdir(mode=0o700)
        dependent = result(work, state_home, *incremental)
        report = result(work, state_home, "backup", "storage")
        rows = {row["manifest"]: row for row in report["backup_requests"]}
        assert rows[base["manifest"]]["depending_requests"] == 1
        assert rows[dependent["manifest"]]["base_manifest"] == base["manifest"]
        assert report["saves_without_active_receipt"] == 0

        # Remove only the optional extension from this disposable fixture.
        # The receipts and archive bytes remain the same as in a legacy Store.
        monkeypatch.setenv("XDG_STATE_HOME", str(state_home))
        context = cli_context.discover(work)
        with closing(sqlite3.connect(context.store / "metadata.sqlite3")) as db:
            db.executescript(
                "DROP TABLE archive_dependency; DROP TABLE archive_retirement;"
            )
        unknown = invoke(work, state_home, *rotate, base["manifest"], code=1)
        assert b"unknown dependency" in unknown.stderr
        tracked_base = result(
            work, state_home, "backup", "track", str(full), *recovery_options(base, key)
        )
        assert tracked_base["base_manifest"] is None and tracked_base["recorded"]

        disconnected = tmp_path / "offline-base"
        full.rename(disconnected)
        track = (
            "backup",
            "track",
            str(delta),
            *recovery_options(dependent, key),
        )
        tracked = result(work, state_home, *track)
        assert tracked["base_manifest"] == base["manifest"] and tracked["recorded"]
        assert not result(work, state_home, *track)["recorded"]
        protected = invoke(work, state_home, *rotate, base["manifest"], code=1)
        assert b"still needs this full archive" in protected.stderr
        assert b"Retire its verified incremental archive first." in protected.stderr

        assert result(work, state_home, *rotate, dependent["manifest"])["recorded"]
        assert not result(work, state_home, *rotate, dependent["manifest"])["recorded"]
        with open_archive(replacement) as artifact:
            readback = _readback(
                artifact,
                manifest=artifact.completion.manifest,
                receipt_key=bytes.fromhex(public),
                key_path=key,
            )
            entry = next(iter(readback.catalog.objects.values()))
        blob = replacement / "blobs" / entry.hex()
        missing = tmp_path / "missing-ciphertext"
        blob.rename(missing)
        refused = invoke(work, state_home, *rotate, base["manifest"], code=1)
        assert b"missing" in refused.stderr
        assert (
            result(work, state_home, "backup", "status", "--key", "full")["request"][
                "state"
            ]
            == "Verified"
        )
        missing.rename(blob)
        assert result(work, state_home, *rotate, base["manifest"])["recorded"]
        assert delta.is_dir() and disconnected.is_dir() and replacement.is_dir()
        final = result(work, state_home, "backup", "storage")
        assert [
            (row["state"], row["depending_requests"])
            for row in final["backup_requests"]
        ] == [
            ("Verified", 0),
            ("Retired", 0),
            ("Retired", 0),
        ]
        assert final["saves_without_active_receipt"] == 0
        assert (
            result(work, state_home, "backup", "status", "--key", "full")["request"][
                "state"
            ]
            == "Retired"
        )
        disconnected.rename(full)
        after = invoke(
            work,
            state_home,
            "backup",
            "create",
            str(tmp_path / "future"),
            "--key",
            "future",
            *options,
            *base_flags,
            code=1,
        )
        assert b"active verified receipt" in after.stderr


def test_retire_with_exact_ranges_above_full_archive_limit(
    tmp_path, monkeypatch, capsys
):
    work, _, state = project(tmp_path)
    story = work / "story"
    start = result(work, state, "init")
    sibling = work.with_name("sibling")
    result(work.parent, state, "attach", sibling, "--from", start["reference"])
    (sibling / "story").write_bytes(b"another Space\x00")
    sibling_save = result(sibling, state, "save")
    story.write_bytes(b"first edit\x00")
    first_save = result(work, state, "save")
    story.write_bytes(b"second edit\x00")
    second_save = result(work, state, "save")
    key, full = tmp_path / "offline", tmp_path / "full"
    with signer(tmp_path) as (socket, public):
        signing = create_options(key, socket, public)[2:]
        old = result(work, state, "backup", "create", full, "--key", "full", *signing)
        story.write_bytes(b"after the archive\x00")
        result(work, state, "save")
        with monkeypatch.context() as small:
            small.chdir(work)
            small.setenv("XDG_STATE_HOME", str(state))
            small.setattr(archive_limits, "SAVES", 5)
            assert (
                cli.main(
                    [
                        "backup",
                        "create",
                        str(tmp_path / "oversize"),
                        "--key",
                        "oversize",
                        *signing,
                        "--json",
                    ]
                )
                == 1
            )
            assert json.loads(capsys.readouterr().err)["code"] == "ResourceLimit"

        delta = tmp_path / "later-drive" / "delta"
        incremental = (
            "backup",
            "create",
            delta,
            "--key",
            "incremental",
            *signing,
            "--base",
            full,
            "--base-manifest",
            old["manifest"],
        )
        invoke(work, state, *incremental, code=1)

        def save_range(checkout, name, first, last):
            path = tmp_path / name
            return path, result(
                checkout,
                state,
                "backup",
                "create",
                path,
                "--key",
                name,
                *signing,
                "--from-save",
                str(first),
                "--through-save",
                str(last),
            )

        partial = save_range(work, "partial", 0, 0)
        first = save_range(work, "first", 0, 1)
        later = save_range(work, "later", 2, 3)
        other_space = save_range(sibling, "other", 0, 1)

        def rotate(old_receipt, primary, *extra):
            path, receipt = primary
            return (
                "backup",
                "retire",
                path,
                *recovery_options(receipt, key),
                "--retire-manifest",
                old_receipt["manifest"],
                *(
                    option
                    for directory, pin in extra
                    for option in ("--also-replace-with", directory, pin["manifest"])
                ),
            )

        cover = rotate(old, first, later, other_space)
        pending = invoke(work, state, *cover, code=1)
        assert (
            b"Complete the request and retire its incremental archive first."
            in pending.stderr
        )
        delta.parent.mkdir(mode=0o700)
        dependent = result(work, state, *incremental)
        blocked = invoke(work, state, *cover, code=1)
        assert b"Retire its verified incremental archive first." in blocked.stderr
        assert result(work, state, *rotate(dependent, later, other_space, first))[
            "recorded"
        ]

        missing = invoke(work, state, *rotate(old, partial, later, other_space), code=1)
        assert b"missing one or more exact Saves" in missing.stderr
        missing_space = invoke(work, state, *rotate(old, first, later), code=1)
        assert b"missing one or more exact Saves" in missing_space.stderr
        with open_archive(other_space[0]) as artifact:
            readback = _readback(
                artifact,
                manifest=artifact.completion.manifest,
                receipt_key=bytes.fromhex(public),
                key_path=key,
            )
            entry = next(iter(readback.catalog.objects.values()))
        object_path = other_space[0] / "blobs" / entry.hex()
        hiding = tmp_path / "hidden-object"
        object_path.rename(hiding)
        unreadable = invoke(work, state, *cover, code=1)
        assert b"missing" in unreadable.stderr
        assert (
            result(work, state, "backup", "status", "--key", "full")["request"]["state"]
            == "Verified"
        )
        hiding.rename(object_path)

        selected = [receipt["manifest"] for _, receipt in (first, later, other_space)]
        retired = result(work, state, *cover)
        assert retired["recorded"] and retired["replacement_manifests"] == selected
        assert result(work, state, *rotate(old, other_space, first, later)) == {
            **retired,
            "recorded": False,
        }
        different = invoke(
            work,
            state,
            *rotate(old, partial, first, later, other_space),
            "--json",
            code=1,
        )
        assert json.loads(different.stderr)["code"] == "RequestMismatch"
        assert result(work, state, *rotate(partial[1], first))["recorded"]
        assert not result(work, state, *rotate(partial[1], first))["recorded"]

    report = result(work, state, "backup", "storage")
    assert report["saves_without_active_receipt"] == 0
    requests = {row["manifest"]: row for row in report["backup_requests"]}
    assert requests[old["manifest"]]["state"] == "Retired"
    assert requests[old["manifest"]]["replacement_generations"] == [
        requests[manifest]["generation"] for manifest in selected
    ]
    assert all(
        directory.is_dir()
        for directory in (full, delta, first[0], later[0], other_space[0])
    )
    full.rename(tmp_path / "offline-full")
    fresh = tmp_path / "fresh"
    for (path, receipt), saved, expected in (
        (first, first_save, b"first edit\x00"),
        (later, second_save, b"second edit\x00"),
        (other_space, sibling_save, b"another Space\x00"),
    ):
        recovered = result(
            tmp_path,
            fresh,
            "backup",
            "recover",
            path,
            *recovery_options(receipt, key),
            "--save",
            saved["reference"],
        )
        destination = work.with_name(f"recovered-{path.name}")
        result(tmp_path, fresh, "attach", destination, "--from", recovered["reference"])
        assert (destination / "story").read_bytes() == expected


@pytest.mark.parametrize("scope", ["operation", "shared"])
def test_save_ranges_cannot_retire_non_save_history(tmp_path, scope):
    work, _, state = project(tmp_path)
    result(work, state, "init")
    key, full, range_path = (tmp_path / name for name in ("offline", "full", "range"))
    with signer(tmp_path) as (socket, public):
        if scope == "operation":
            work.joinpath("story").write_bytes(b"Saved edit\x00")
            result(work, state, "save")
            work.joinpath("story").write_bytes(b"Displaced bytes\x00")
            preview = result(work, state, "restore", "0", "--key", "back")
            result(
                work, state, "restore", "--key", "back", "--confirm", preview["confirm"]
            )
        else:
            publisher = external_signer(tmp_path / "publisher").public_key.hex()
            result(
                work,
                state,
                "team",
                "init",
                "--publisher",
                publisher,
                "--reviewer",
                public,
                "--signer-socket",
                socket,
            )
        latest = max(row["save"] for row in result(work, state, "history")["saves"])
        signing = create_options(key, socket, public)[2:]
        old = result(work, state, "backup", "create", full, "--key", "full", *signing)
        replacement = result(
            work,
            state,
            "backup",
            "create",
            range_path,
            "--key",
            "range",
            *signing,
            "--from-save",
            "0",
            "--through-save",
            str(latest),
        )
        blocked = invoke(
            work,
            state,
            "backup",
            "retire",
            range_path,
            *recovery_options(replacement, key),
            "--retire-manifest",
            old["manifest"],
            code=1,
        )
    assert b"other recovery roots outside completed Saves" in blocked.stderr
    assert (
        result(work, state, "backup", "status", "--key", "full")["request"]["state"]
        == "Verified"
    )
