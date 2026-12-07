"""Exercise ten publishers using separate Stores and OpenSSH agents on one host."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import shake_256
from pathlib import Path

from test_cli_backup import signer
from test_contextual_cli import invoke, result
from yeokcham.reference_offer_io import read_offer


@dataclass(frozen=True)
class Peer:
    work: Path
    state: Path
    key: Path
    socket: Path

    @property
    def sign(self):
        return ("--author", self.key, "--signer-socket", self.socket)

    def command(self, *args):
        return result(self.work, self.state, *args)

    def refuse(self, *args):
        return invoke(self.work, self.state, *args, "--json", code=1)


def identity(directory, stack):
    directory.mkdir()
    socket, _ = stack.enter_context(signer(directory))
    return directory / "signer.pub", socket


def clone(base, name, offer, trust, key, socket):
    parent = base / name
    parent.mkdir(mode=0o700)
    peer = Peer(parent / "project", base / f"{name}-state", key, socket)
    result(parent, peer.state, "clone", offer, peer.work, "--trust", trust)
    return peer


def share(peer, save, offer, *paths):
    return peer.command(
        "share", str(save), *paths, *peer.sign, "--key", offer.name, "--offer", offer
    )["record"]


def approve(peer, *records):
    selection = [value for record in records for value in ("--select", record)]
    return peer.command("review", "approve", *selection, *peer.sign)


def accept(peer, intent, *records):
    approved = approve(peer, *records)
    assert approved["status"] == "Recorded"
    preview = peer.command(
        "preview", *records, "--author", peer.key, "--write-intent", intent
    )
    command = ("accept", intent, "--key", intent.name, "--signer-socket", peer.socket)
    committed = peer.command(*command)
    assert committed["state"] == preview["state"]
    assert peer.command(*command) == committed
    return committed


def test_compact_offer_reuses_the_exact_accepted_base(tmp_path):
    with ExitStack() as signers:
        reviewer_key, reviewer_socket = identity(tmp_path / "reviewer", signers)
        author_key, author_socket = identity(tmp_path / "author", signers)
        work = tmp_path / "draft" / "project"
        work.parent.mkdir(mode=0o700)
        work.mkdir()
        catalog = shake_256(b"accepted catalog fixture").digest(512 * 1024)
        (work / "catalog.bin").write_bytes(catalog)
        reviewer = Peer(work, tmp_path / "draft-state", reviewer_key, reviewer_socket)
        author = Peer(work, reviewer.state, author_key, author_socket)
        reviewer.command("init")
        reviewer.command(
            "team",
            "init",
            "--publisher",
            author_key,
            "--reviewer",
            reviewer_key,
            "--signer-socket",
            reviewer_socket,
        )
        first_invite = tmp_path / "genesis"
        first = reviewer.command("invite", first_invite, *reviewer.sign)
        recipient = clone(
            tmp_path,
            "recipient",
            first_invite,
            first["clone_trust"],
            reviewer_key,
            reviewer_socket,
        )

        baseline = share(author, 0, tmp_path / "baseline.offer", "catalog.bin")
        base = accept(reviewer, tmp_path / "baseline.intent", baseline)
        base_offer = tmp_path / "catalog"
        invited = reviewer.command("invite", base_offer, *reviewer.sign)
        (work / "guide.md").write_text("Use the catalog offline.\n")
        (work / "private.txt").write_text("Unselected draft.\n")
        save = author.command("save")["save"]
        compact_path, full_path = tmp_path / "compact.offer", tmp_path / "full.offer"
        args = ("share", str(save), "guide.md", *author.sign, "--key", "guide")
        compact = author.command(*args, "--offer", compact_path, "--compact")
        full = author.command(*args, "--offer", full_path)
        revision = compact["record"]
        assert compact["compact_offer"] and compact["basis"] == base["record"]
        assert (full["record"], full["state"]) == (revision, compact["state"])
        full_offer, compact_offer = read_offer(full_path), read_offer(compact_path)
        assert full_offer.candidate == compact_offer.candidate
        assert compact_offer.compact and not full_offer.compact
        assert compact_path.stat().st_size < full_path.stat().st_size / 10
        prepared = author.command(
            "share",
            str(save),
            "guide.md",
            "--author",
            author.key,
            "--key",
            "guide",
            "--prepare",
        )
        delegated = tmp_path / "delegated.offer"
        signed = author.command(
            "publish",
            prepared["publication_reference"],
            "--signer-socket",
            author.socket,
            "--offer",
            delegated,
            "--compact",
        )
        assert (
            signed["record"] == revision
            and delegated.read_bytes() == compact_path.read_bytes()
        )

        absent = recipient.refuse("receive", compact_path, "--record", revision)
        assert base["record"].encode() in absent.stderr
        assert b"Receive a trusted invitation" in absent.stderr
        recipient.command("receive", base_offer, "--trust", invited["clone_trust"])
        assert (
            recipient.command("receive", compact_path, "--record", revision)["record"]
            == revision
        )
        assert (
            recipient.command("receive", full_path, "--record", revision)["record"]
            == revision
        )
        assert (
            recipient.command("receive", compact_path, "--record", revision)["record"]
            == revision
        )
        patch = recipient.command("preview", revision, "--published")
        assert [change["path"] for change in patch["comparison"]["changes"]] == [
            "guide.md"
        ]

        recipient.command("catch-up", "--record", base["record"], *recipient.sign)
        accepted = accept(recipient, tmp_path / "guide.intent", revision)
        checkout = recipient.work.parent / "verified"
        recipient.command("checkout", accepted["record"], checkout)
        assert (checkout / "catalog.bin").read_bytes() == catalog
        assert (checkout / "guide.md").read_text() == "Use the catalog offline.\n"
        assert not (checkout / "private.txt").exists()


def test_one_machine_team_conflict_and_offboarding_pilot(tmp_path):
    with ExitStack() as signers:
        root, root_socket = identity(tmp_path / "authority", signers)
        reviewer_key, reviewer_socket = identity(tmp_path / "reviewer-key", signers)
        publishers = [identity(tmp_path / f"k{i}", signers) for i in range(10)]
        work = tmp_path / "reviewer" / "project"
        work.parent.mkdir(mode=0o700)
        work.mkdir()
        reviewer = Peer(
            work, tmp_path / "reviewer-state", reviewer_key, reviewer_socket
        )
        reviewer.command("init")
        options = [arg for key, _ in publishers[:9] for arg in ("--publisher", key)]
        setup = reviewer.command(
            "team",
            "init",
            *options,
            "--reviewer",
            reviewer_key,
            "--root",
            root,
            "--signer-socket",
            root_socket,
        )
        tenth_key, tenth_socket = publishers[-1]
        added = reviewer.command(
            "team", "add", "--publisher", tenth_key, "--signer-socket", root_socket
        )
        assert added["status"] == "PublisherAdded" and added["epoch"] != setup["epoch"]
        assert (
            reviewer.command(
                "team", "add", "--publisher", tenth_key, "--signer-socket", root_socket
            )["status"]
            == "PublisherUnchanged"
        )

        (work / "delivery.txt").write_text("Delivery is Tuesday.\n")
        (work / "payload.bin").write_bytes(b"base\0")
        (work / "tree").mkdir()
        (work / "tree" / "item.txt").write_bytes(b"base\n")
        (work / "reviewer-note.txt").write_bytes(b"reviewer's unsaved work\n")
        seed = reviewer.command("save")["save"]
        first_publisher = Peer(work, reviewer.state, *publishers[0])
        baseline = share(
            first_publisher,
            seed,
            tmp_path / "baseline.offer",
            "delivery.txt",
            "payload.bin",
            "tree",
        )
        initial = accept(reviewer, tmp_path / "baseline.intent", baseline)
        starting_offer = tmp_path / "common"
        starting = reviewer.command("invite", starting_offer, *reviewer.sign)

        def propose(index):
            peer = clone(
                tmp_path,
                f"p{index}",
                starting_offer,
                starting["clone_trust"],
                *publishers[index],
            )
            assert (peer.work / "delivery.txt").read_text() == "Delivery is Tuesday.\n"
            assert not (peer.work / "reviewer-note.txt").exists()
            (peer.work / "delivery.txt").write_text(f"Delivery is option {index}.\n")
            (peer.work / "private.txt").write_text(f"Private draft {index}\n")
            independent = f"contribution-{index}.txt"
            (peer.work / independent).write_text(f"Contribution {index}\n")
            extra = ()
            if index == 0:
                (peer.work / "tree" / "item.txt").unlink()
                (peer.work / "tree").rmdir()
                (peer.work / "payload.bin").write_bytes(b"first\0")
                extra = ("payload.bin", "--delete", "tree")
            if index == 1:
                (peer.work / "tree" / "item.txt").write_bytes(b"amended\n")
                (peer.work / "payload.bin").write_bytes(b"second\0")
                extra = ("payload.bin", "tree/item.txt")
            save = peer.command("save")["save"]
            overlap = tmp_path / f"overlap-{index}.offer"
            clean = tmp_path / f"clean-{index}.offer"
            return (
                (overlap, share(peer, save, overlap, "delivery.txt", *extra)),
                (clean, share(peer, save, clean, independent)),
            )

        with ThreadPoolExecutor(max_workers=4) as workers:
            offers = tuple(workers.map(propose, range(10)))
        (work / "reviewer-note.txt").write_bytes(b"later unsaved reviewer work\n")
        for pair in reversed(offers):
            for offer, record in pair:
                assert (
                    reviewer.command("receive", offer, "--record", record)["record"]
                    == record
                )
        overlaps, clean = (
            tuple(record for _, record in group) for group in zip(*offers, strict=True)
        )
        refused_path = tmp_path / "refused.intent"
        for count in range(3, 11):
            selection = overlaps[:count]
            output = reviewer.refuse(
                "preview",
                *selection,
                "--author",
                reviewer_key,
                "--write-intent",
                refused_path,
            )
            reply = json.loads(output.stdout)["result"]
            assert reply["selected"] == sorted(selection)
            assert not refused_path.exists()
            assert {
                (line["record"], line["path"], line["line"])
                for line in reply["conflict_lines"]
            } == {
                (record, "delivery.txt", f"Delivery is option {i}.")
                for i, record in enumerate(selection)
            }
            if count <= 6:
                assert reply["status"] == "Conflicted"
                by_path = {
                    b"/".join(bytes.fromhex(part) for part in path): set(sources)
                    for path, sources in zip(
                        reply["conflicts"], reply["conflict_sources"], strict=True
                    )
                }
                assert by_path == {
                    b"delivery.txt": set(selection),
                    b"payload.bin": set(overlaps[:2]),
                    b"tree": set(overlaps[:2]),
                }
            else:
                assert reply["status"] == "ChoiceRequired"
                assert reply["merge_limit"] == {
                    "dimension": "frontier",
                    "path_hex": [b"delivery.txt".hex()],
                    "limit": 6,
                    "observed": count,
                }
        human = invoke(
            reviewer.work, reviewer.state, "preview", *overlaps, code=1
        ).stdout
        assert b"delivery.txt has 10 competing changes" in human
        assert b"Select compatible revisions or share a revised proposal." in b" ".join(
            human.split()
        )
        assert human.count(b"Signing key: SHA256:") == 10
        assert b'Proposed line in delivery.txt  "Delivery is option 9."' in human
        assert b"preview RECORD to read a revision's full diff." in human
        assert reviewer.command("status")["accepted"]["record"] == initial["record"]
        for record in overlaps:
            preview = reviewer.command("preview", record)
            assert preview["review_status"] == "ReviewRequired"

        # Choose one delivery version and all ten independent contributions.
        final_selection = (*clean, overlaps[2])
        ready = reviewer.command("preview", *final_selection)
        assert ready == reviewer.command("preview", *reversed(final_selection))
        assert len(ready["changes"]) == 11
        accepted = accept(reviewer, tmp_path / "combined.intent", *final_selection)

        latest_dir = tmp_path / "current"
        latest = reviewer.command("invite", latest_dir, *reviewer.sign)
        disconnected = clone(
            tmp_path,
            "disconnected",
            latest_dir,
            latest["clone_trust"],
            tenth_key,
            tenth_socket,
        )
        stale_peer = clone(
            tmp_path, "stale", latest_dir, latest["clone_trust"], *publishers[8]
        )
        for peer in (disconnected, stale_peer):
            assert (peer.work / "delivery.txt").read_text() == "Delivery is option 2.\n"
            assert (peer.work / "payload.bin").read_bytes() == b"base\0"
            assert (peer.work / "tree" / "item.txt").read_bytes() == b"base\n"
            assert sorted(item.name for item in peer.work.iterdir()) == sorted(
                [f"contribution-{i}.txt" for i in range(10)]
                + [".yeokcham-v2", "delivery.txt", "payload.bin", "tree"]
            )
        assert (
            disconnected.command("status")["accepted"]["record"] == accepted["record"]
        )

        revoke = (
            "team",
            "revoke",
            "--publisher",
            tenth_key,
            "--signer-socket",
            root_socket,
        )
        revoked = reviewer.command(*revoke)
        assert revoked["status"] == "PublisherRevoked"
        assert reviewer.command(*revoke)["status"] == "PublisherUnchanged"
        update_dir = tmp_path / "membership"
        update = reviewer.command("invite", update_dir, *reviewer.sign)
        assert update["record"] == latest["record"]
        assert update["clone_trust"] != latest["clone_trust"]

        (disconnected.work / "delivery.txt").write_text("Offline draft\n")
        (disconnected.work / "private.txt").write_text("Unpublished offline note\n")
        save = disconnected.command("save")["save"]
        late_path = tmp_path / "late.offer"
        late = share(disconnected, save, late_path, "delivery.txt")
        failure = reviewer.refuse("receive", late_path, "--record", late)
        assert b"current authority head changed" in failure.stderr
        stale_peer.command("receive", late_path, "--record", late)
        assert stale_peer.command("preview", late)["review_status"] == "ReviewRequired"
        (stale_peer.work / "private.txt").write_text("Unpublished stale peer note\n")
        update_args = ("receive", update_dir, "--trust", update["clone_trust"])
        for peer in (stale_peer, disconnected):
            assert peer.command(*update_args)["record"] == accepted["record"]
            assert peer.command(*update_args)["record"] == accepted["record"]
        rollback = stale_peer.refuse(
            "receive", latest_dir, "--trust", latest["clone_trust"]
        )
        assert b"omits a locally recorded head" in rollback.stderr
        assert (
            stale_peer.command("receive", late_path, "--record", late)["record"] == late
        )
        historical = json.loads(stale_peer.refuse("preview", late).stdout)["result"]
        assert historical["status"] == "ChoiceRequired"
        assert "absent from the current review roster" in historical["reason"]
        assert "+Offline draft\n" in historical["comparison"]["changes"][0]["patch"]
        assert "signing_bytes_hex" not in historical
        blocked_offer = tmp_path / "revoked.offer"
        denied = disconnected.refuse(
            "share",
            str(save),
            "delivery.txt",
            *disconnected.sign,
            "--key",
            "current-epoch",
            "--offer",
            blocked_offer,
        )
        assert b"author has no exact authority grant" in denied.stderr
        assert not blocked_offer.exists()

        (stale_peer.work / "delivery.txt").write_text("Delivery is confirmed.\n")
        save = stale_peer.command("save")["save"]
        followup_offer = tmp_path / "followup.offer"
        followup = share(stale_peer, save, followup_offer, "delivery.txt")
        reviewer.command("receive", followup_offer, "--record", followup)
        final = accept(reviewer, tmp_path / "followup.intent", followup)
        verification = tmp_path / "final"
        final_offer = reviewer.command("invite", verification, *reviewer.sign)
        fresh = clone(
            tmp_path,
            "verified",
            verification,
            final_offer["clone_trust"],
            reviewer_key,
            reviewer_socket,
        )
        assert fresh.command("status")["accepted"]["state"] == final["state"]
        assert (fresh.work / "delivery.txt").read_text() == "Delivery is confirmed.\n"
        assert all(
            (fresh.work / f"contribution-{i}.txt").read_text() == f"Contribution {i}\n"
            for i in range(10)
        )
        assert not (fresh.work / "private.txt").exists()
        assert not (fresh.work / "reviewer-note.txt").exists()
        assert (
            reviewer.work / "reviewer-note.txt"
        ).read_bytes() == b"later unsaved reviewer work\n"
        assert (reviewer.work / "delivery.txt").read_text() == "Delivery is Tuesday.\n"
        assert (
            disconnected.work / "private.txt"
        ).read_text() == "Unpublished offline note\n"
        assert (
            stale_peer.work / "private.txt"
        ).read_text() == "Unpublished stale peer note\n"


def test_share_uses_clone_base_when_local_shared_selection_is_behind(tmp_path):
    with ExitStack() as signers:
        reviewer_key, reviewer_socket = identity(tmp_path / "r", signers)
        publisher_key, publisher_socket = identity(tmp_path / "p", signers)
        parent = tmp_path / "leader"
        parent.mkdir(mode=0o700)
        work = parent / "project"
        work.mkdir()
        reviewer = Peer(work, tmp_path / "leader-state", reviewer_key, reviewer_socket)
        publisher = Peer(work, reviewer.state, publisher_key, publisher_socket)
        (work / "schedule.txt").write_bytes(b"Delivery is Tuesday.\n")
        (work / "checklist.txt").write_bytes(b"Confirm packaging.\n")
        reviewer.command("init")
        reviewer.command(
            "team",
            "init",
            "--publisher",
            publisher_key,
            "--reviewer",
            reviewer_key,
            "--signer-socket",
            reviewer_socket,
        )
        initial = share(
            publisher, 0, tmp_path / "tuesday.offer", "schedule.txt", "checklist.txt"
        )
        tuesday = accept(reviewer, tmp_path / "tuesday.intent", initial)
        first_offer = tmp_path / "tuesday"
        first = reviewer.command("invite", first_offer, *reviewer.sign)
        peer = clone(
            tmp_path,
            "peer",
            first_offer,
            first["clone_trust"],
            publisher_key,
            publisher_socket,
        )
        (peer.work / "private.txt").write_bytes(b"local notes\n")

        (work / "schedule.txt").write_bytes(b"Delivery is Friday.\n")
        save = reviewer.command("save")["save"]
        changed = share(publisher, save, tmp_path / "friday.offer", "schedule.txt")
        friday = accept(reviewer, tmp_path / "friday.intent", changed)
        next_offer = tmp_path / "friday"
        newer = reviewer.command("invite", next_offer, *reviewer.sign)
        receipt = peer.command("receive", next_offer, "--trust", newer["clone_trust"])
        assert receipt["offered_record"] == friday["record"]
        assert receipt["record"] == tuesday["record"]
        human = invoke(
            peer.work,
            peer.state,
            "receive",
            next_offer,
            "--trust",
            newer["clone_trust"],
        ).stdout
        assert b"To open the offered version in a new checkout" in human
        assert b"Add --carry to preview keeping private edits" in human
        status = invoke(peer.work, peer.state, "status").stdout
        assert b"Checkout base and selected review record" in status
        assert b"use checkout RECORD DIRECTORY" in status
        assert b"Use update RECORD" not in status
        current = Peer(
            peer.work.with_name("current"), peer.state, publisher_key, publisher_socket
        )
        result(
            current.work.parent,
            current.state,
            "clone",
            next_offer,
            current.work,
            "--trust",
            newer["clone_trust"],
        )
        status = current.command("status")
        assert status["accepted"]["record"] == tuesday["record"]
        assert status["checkout_base"] == friday["record"]
        status_lines = invoke(current.work, current.state, "status").stdout.splitlines()
        for label, receipt in (
            (b"Checkout and publication base:", friday),
            (b"Selected shared record for review:", tuesday),
        ):
            assert (
                status_lines[status_lines.index(label) + 1]
                == receipt["record"].encode()
            )
        assert b"Received shared record:" not in status_lines
        preview_lines = invoke(
            current.work, current.state, "catch-up"
        ).stdout.splitlines()
        selected = preview_lines.index(b"Selected shared record for review:")
        offered = preview_lines.index(b"Record to select:")
        assert preview_lines[selected + 1] == tuesday["record"].encode()
        assert preview_lines[offered + 1] == friday["record"].encode()
        assert (current.work / "schedule.txt").read_bytes() == b"Delivery is Friday.\n"

        (current.work / "checklist.txt").write_bytes(
            b"Confirm packaging.\nConfirm loading bay.\n"
        )
        saved = current.command("save")
        outgoing = tmp_path / "checklist.offer"
        publication = current.command(
            "share",
            str(saved["save"]),
            "checklist.txt",
            *current.sign,
            "--key",
            "checklist",
            "--offer",
            outgoing,
        )
        assert publication["basis"] == friday["record"]
        assert (
            current.command(
                "share",
                str(saved["save"]),
                "checklist.txt",
                *current.sign,
                "--key",
                "checklist",
                "--offer",
                outgoing,
            )
            == publication
        )
        reviewer.command("receive", outgoing, "--record", publication["record"])
        preview = reviewer.command("preview", publication["record"])
        assert preview["parent"] == friday["record"]
        assert [change["path"] for change in preview["changes"]] == ["checklist.txt"]

        behind = Peer(peer.work, peer.state, reviewer_key, reviewer_socket)
        original = {
            file.name: file.read_bytes()
            for file in peer.work.iterdir()
            if file.is_file()
        }
        peer.command("receive", outgoing, "--record", publication["record"])
        blocked = peer.refuse("preview", publication["record"])
        assert b"Run yeokcham-v2 catch-up" in blocked.stdout
        signed = peer.command("preview", publication["record"], "--published")
        assert signed["status"] == "PublishedRevision"
        assert signed["parent"] == friday["record"]
        assert signed["state"] == publication["state"]
        assert [change["path"] for change in signed["comparison"]["changes"]] == [
            "checklist.txt"
        ]
        assert "+Confirm loading bay.\n" in signed["comparison"]["changes"][0]["patch"]
        intent_path = tmp_path / "published.intent"
        invalid = peer.refuse(
            "preview",
            publication["record"],
            "--published",
            "--author",
            reviewer_key,
            "--write-intent",
            intent_path,
        )
        assert b"takes no signing options" in invalid.stderr
        assert not intent_path.exists()
        assert peer.command("status")["accepted"]["record"] == tuesday["record"]
        update = behind.command("catch-up")
        assert update["status"] == "CatchUpAvailable"
        assert update["record"] == tuesday["record"]
        assert update["target"] == friday["record"]
        advance = ("catch-up", "--record", update["target"])
        stale = behind.refuse("catch-up", "--record", tuesday["record"], *behind.sign)
        assert json.loads(stale.stderr)["code"] == "Stale"
        unauthorized = peer.refuse(*advance, *peer.sign)
        assert b"author has no exact authority grant" in unauthorized.stderr
        assert behind.command("status")["accepted"]["record"] == tuesday["record"]
        selected = behind.command(*advance, *behind.sign)
        assert selected == {
            "status": "CaughtUp",
            "record": friday["record"],
            "state": friday["state"],
        }
        assert behind.command(*advance, *behind.sign)["status"] == "UpToDate"
        opened = behind.command("preview", publication["record"])
        assert opened["parent"] == friday["record"]
        assert opened["review_status"] == "ReviewRequired"
        assert (
            accept(behind, tmp_path / "checklist.intent", publication["record"])[
                "record"
            ]
            != friday["record"]
        )
        assert (
            json.loads(behind.refuse(*advance, *behind.sign).stderr)["code"] == "Stale"
        )
        assert {
            file.name: file.read_bytes()
            for file in peer.work.iterdir()
            if file.is_file()
        } == original

        delegated = Peer(
            peer.work.with_name("delegated"),
            peer.state,
            publisher_key,
            publisher_socket,
        )
        current.command("attach", delegated.work, "--from", saved["reference"])
        next_revision = delegated.command(
            "share", "0", "checklist.txt", *delegated.sign, "--key", "delegated"
        )
        assert next_revision["basis"] == friday["record"]
        assert (peer.work / "schedule.txt").read_bytes() == b"Delivery is Tuesday.\n"
        assert (peer.work / "private.txt").read_bytes() == b"local notes\n"
        assert not (delegated.work / "private.txt").exists()
