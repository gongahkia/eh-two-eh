"""Independent process-death, sync-order and authority checks for M2.3B.2."""

import errno
import hashlib
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

import persistent_attachment_reference as reference
from native_probe import guard_root
from operation_vectors import wire
from yeokcham.observation import ObservationRefused, observe_directory

CLAIM_DOMAIN = b"yeokcham/space-attachment-claim/v1\0"
SEAL_DOMAIN = b"yeokcham/space-attachment-intent/v2\0"
BOOT_PATH = Path("/proc/sys/kernel/random/boot_id")
BOUNDARIES = (
    # Phase, SQL row counts, expected owned slot, marker synced, parents synced.
    ("before-claim", (0, 0, 0), None, False, False),
    ("claim-committed", (1, 0, 0), None, False, False),
    ("stage-created", (1, 0, 0), "stage", False, False),
    ("marker-created", (1, 0, 0), "stage", False, False),
    ("stage-synced", (1, 0, 0), "stage", True, False),
    ("before-publication", (1, 1, 0), "stage", True, False),
    ("published", (1, 1, 0), "live", True, False),
    ("parents-synced", (1, 1, 0), "live", True, True),
    ("activation-rollback", (1, 1, 0), "live", True, True),
    ("activation-committed", (1, 1, 1), "live", True, True),
    ("activation-journal-sync", (1, 1, 0), "live", True, True),
)


def connected(job, mode="ro"):
    db = job.store / "metadata.sqlite3"
    return sqlite3.connect(
        f"{db.as_uri()}?mode={mode}&vfs=unix", uri=True, autocommit=True
    )


def native(job, path, kind):
    flags = os.O_CLOEXEC | os.O_NOFOLLOW
    flags |= os.O_DIRECTORY if kind == 2 else 0
    fd = os.open(path, flags)
    try:
        handle = subprocess.check_output(
            [job.handle, str(fd)], pass_fds=(fd,), timeout=10
        ).split()
        mount, major, minor, actual_kind, inode = map(int, handle[:5])
        info = os.fstat(fd)
        assert (major, minor, inode, actual_kind) == (
            os.major(info.st_dev),
            os.minor(info.st_dev),
            info.st_ino,
            kind,
        )
    finally:
        os.close(fd)
    return [
        0,
        UUID(BOOT_PATH.read_text().strip()).bytes,
        mount.to_bytes(8, "big"),
        major,
        minor,
        kind,
        77,
        bytes.fromhex(handle[5].decode("ascii")),
    ]


def binding(job, path):
    home = Path("/home")
    parts = path.relative_to(home).parts
    paths = [home.joinpath(*parts[:i]) for i in range(len(parts) + 1)]
    return [list(map(os.fsencode, parts)), [native(job, item, 2) for item in paths]]


def membership(path):
    # Paths inspected here are fixture trees after their writer has exited.
    return {p.name for p in path.iterdir()}


def inspect_rows(job, expected, slot):
    with closing(connected(job)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        (repo,) = db.execute("SELECT id FROM repository").fetchone()
        claims = db.execute("SELECT * FROM attachment_claim").fetchall()
        seals = db.execute("SELECT * FROM attachment_seal").fetchall()
        active = db.execute("SELECT * FROM attachment_active").fetchall()
    assert tuple(map(len, (claims, seals, active))) == expected
    assert job.stage.exists() == (slot == "stage")
    assert job.live.exists() == (slot == "live")
    if not claims:
        return claims, seals, active
    parent, stage_parent = binding(job, job.parent), binding(job, job.staging)
    raw = wire(
        [
            12,
            1,
            repo,
            job.space,
            job.token,
            job.request,
            parent,
            job.leaf,
            stage_parent,
            reference.EMPTY,
        ]
    )
    cid = hashlib.sha256(CLAIM_DOMAIN + raw).digest()
    assert claims == [
        (
            cid,
            job.space,
            job.request,
            job.token,
            wire(parent),
            wire(stage_parent),
            job.leaf,
            reference.EMPTY,
            raw,
        )
    ]
    if slot:
        root = getattr(job, slot)
        metadata = root / ".yeokcham-v2"
        marker = metadata / "attachment.cbor"
        assert root.stat().st_mode & 0o777 == 0o700
        if not metadata.exists():
            assert not seals and membership(root) == set()
            return claims, seals, active
        assert membership(root) == {metadata.name}
        assert membership(metadata) == {marker.name}
        assert metadata.stat().st_mode & 0o777 == 0o700
        root_key = native(job, root, 2)
        sid = hashlib.sha256(SEAL_DOMAIN + wire([11, 2, cid, root_key])).digest()
        expected_marker = b"\x86\x0a\x02\x58\x20" + repo + b"\x50" + job.space
        expected_marker += b"\x50" + job.token + b"\x58\x20" + sid
        assert marker.read_bytes() == expected_marker
        assert (marker.stat().st_mode & 0o777, marker.stat().st_nlink) == (0o400, 1)
        if seals:
            assert seals == [
                (
                    cid,
                    sid,
                    wire(root_key),
                    wire(native(job, metadata, 2)),
                    wire(native(job, marker, 0)),
                    expected_marker,
                )
            ]
            assert active == ([(cid, sid)] if expected[2] else [])
    return claims, seals, active


def compile_faults(target):
    # Reuse the previously qualified, exact-descriptor syscall interposer.
    report = (
        Path(__file__).resolve().parents[3] / "docs/v2/implementation/M1B1_REPORT.md"
    )
    code = re.search(
        r"### `commit_fault\.c`\s+```c\n(.*?)\n```", report.read_text(), re.DOTALL
    )
    assert code is not None
    subprocess.run(
        [
            "cc",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-shared",
            "-fPIC",
            "-x",
            "c",
            "-",
            "-ldl",
            "-o",
            target,
        ],
        input=code[1].encode(),
        check=True,
        timeout=30,
    )


def child(phase, payload):
    paths = json.loads(payload)
    parent, stage, store = map(Path, paths[:3])
    # reference.main independently checks the external fixture sentinel and
    # confines the writer to the fixture before reaching either hook below.
    real_sync = os.fsync

    def trace_sync(fd):
        path = Path(os.readlink(f"/proc/self/fd/{fd}"))
        relevant = path == parent or path == stage or path.is_relative_to(stage)
        relevant |= path.is_relative_to(parent)
        try:
            real_sync(fd)
        except OSError as exc:
            if relevant:
                print(json.dumps(["error", str(path), exc.errno]), flush=True)
            raise
        if relevant:
            print(json.dumps(["sync", str(path)]), flush=True)

    def stop(boundary, _run):
        if boundary == phase:
            print(json.dumps(["kill", boundary]), flush=True)
            os.kill(os.getpid(), signal.SIGKILL)
        if boundary == "activation-rollback" and phase == "activation-journal-sync":
            os.environ["M1B1_FAULT_FILE"] = str(store / "metadata.sqlite3-journal")
            os.environ["M1B1_FAULT_MODE"] = "kill-sync"
        if boundary == "published" and phase in ("destination-fsync", "staging-fsync"):
            target = parent if phase == "destination-fsync" else stage
            os.environ["M1B1_FAULT_FILE"] = str(target)
            os.environ["M1B1_FAULT_MODE"] = "ioerr-sync"

    os.fsync = trace_sync
    reference.stop = stop
    sys.argv[1:] = ["normal", payload]
    try:
        reference.main()
    except OSError as exc:
        assert exc.errno == errno.EIO and phase.endswith("-fsync"), exc
        sys.exit(74)


def run(job, phase, shim):
    child_env = {**os.environ, "LD_PRELOAD": str(shim)}
    child_env.pop("M1B1_FAULT_FILE", None)
    child_env.pop("M1B1_FAULT_MODE", None)
    payload = job.command("normal")[-1]
    proc = subprocess.run(
        [sys.executable, "-B", __file__, "child", phase, payload],
        env=child_env,
        capture_output=True,
        timeout=30,
        check=False,
    )
    return proc, [json.loads(row) for row in proc.stdout.splitlines()]


def sync_subsequence(events, expected):
    actual = iter(events)
    for event in expected:
        assert event in actual, (event, events)


def stage_events(job):
    metadata = job.stage / ".yeokcham-v2"
    return [
        ["sync", str(p)]
        for p in (metadata / "attachment.cbor", metadata, job.stage, job.staging)
    ]


def boundary_cases(fixture, shim):
    for phase, expected, slot, marker_synced, parents_synced in BOUNDARIES:
        job = fixture.job(phase)
        proc, events = run(job, phase, shim)
        assert proc.returncode == -signal.SIGKILL, (phase, proc.stderr)
        if phase == "activation-journal-sync":
            assert b"SIGKILL at SQLite sync" in proc.stderr
            # A version-matched writable SQLite connection may recover a hot
            # journal. No application-side sidecar removal is permitted.
            with closing(connected(job, "rw")) as db:
                assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        else:
            assert events[-1] == ["kill", phase]
        if marker_synced:
            sync_subsequence(events, stage_events(job))
        elif slot == "stage":
            assert stage_events(job)[0] not in events
        if parents_synced:
            sync_subsequence(
                events,
                [
                    ["sync", str(job.live)],
                    ["sync", str(job.staging)],
                    ["sync", str(job.parent)],
                ],
            )
        else:
            assert ["sync", str(job.parent)] not in events
        before = inspect_rows(job, expected, slot)
        retry = job.run("retry")
        incomplete = slot == "stage" and not expected[1]
        assert retry.returncode == (75 if incomplete else 0), (phase, retry.stderr)
        if incomplete:
            assert inspect_rows(job, expected, slot) == before
        else:
            after = inspect_rows(job, (1, 1, 1), "live")
            assert before[0] in ([], after[0]) and before[1] in ([], after[1])


def sync_faults(fixture, shim):
    for phase in ("destination-fsync", "staging-fsync"):
        job = fixture.job(phase)
        proc, events = run(job, phase, shim)
        assert proc.returncode == 74 and b"injected IOERR" in proc.stderr, proc.stderr
        target = job.parent if phase == "destination-fsync" else job.staging
        assert events[-1] == ["error", str(target), errno.EIO]
        assert ["sync", str(job.parent)] not in events
        sync_subsequence(events, [*stage_events(job), ["sync", str(job.live)]])
        before = inspect_rows(job, (1, 1, 0), "live")
        result = reference.inspect(job)
        assert (
            result.current == reference.Current.INSTALLED
            and not result.durability_known
        )
        retry, events = run(job, "retry", shim)
        assert retry.returncode == 0, retry.stderr
        sync_subsequence(
            events,
            [
                ["sync", str(job.live)],
                ["sync", str(job.staging)],
                ["sync", str(job.parent)],
            ],
        )
        assert inspect_rows(job, (1, 1, 1), "live")[:2] == before[:2]


def assert_sql_row_is_insufficient(fixture):
    job = fixture.job("raw-sql-after-publication")
    assert job.run("published").returncode == 73
    _, seals, _ = inspect_rows(job, (1, 1, 0), "live")
    with closing(connected(job, "rw")) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("INSERT INTO attachment_active VALUES(?,?)", seals[0][:2])
    assert reference.inspect(job).current != reference.Current.ACTIVE, (
        "a raw SQL activation row made an exact but unsynced installation ActiveVerified"
    )


def root_uniqueness(fixture):
    job, peer = fixture.same_space("unique-native-root")
    assert job.run("before-publication").returncode == 73
    claims, seals, _ = inspect_rows(job, (1, 1, 0), "stage")
    with closing(connected(job, "rw")) as db:
        db.execute("PRAGMA foreign_keys=ON")
        claim = list(claims[0])
        claim[:4] = [bytes(32), reference.OTHER, peer.request, peer.token]
        claim[6] = b"another-leaf"
        db.execute("INSERT INTO attachment_claim VALUES(?,?,?,?,?,?,?,?,?)", claim)
        root = seals[0][2]
        try:
            db.execute(
                "INSERT INTO attachment_seal VALUES(?,?,?,?,?,?)",
                (
                    bytes(32),
                    bytes(32),
                    root,
                    b"different-meta",
                    b"different-marker",
                    b"x",
                ),
            )
        except sqlite3.IntegrityError as exc:
            assert exc.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_UNIQUE
            assert "attachment_seal.root" in str(exc)
        else:
            raise AssertionError("a second Space reserved the same native root")


def identical_root_replacement(fixture):
    job = fixture.job("byte-and-mode-identical-root-replacement")
    assert job.run("published").returncode == 73
    _, seals, _ = inspect_rows(job, (1, 1, 0), "live")
    original = job.live.with_name("original")
    job.live.rename(original)
    job.live.mkdir(mode=0o700)
    metadata = job.live / ".yeokcham-v2"
    metadata.mkdir(mode=0o700)
    marker = metadata / "attachment.cbor"
    marker.write_bytes(seals[0][5])
    marker.chmod(0o400)
    assert membership(job.live) == membership(original)
    assert membership(metadata) == membership(original / metadata.name)
    for item in (job.live, metadata, marker):
        old = original / item.relative_to(job.live)
        assert old.stat().st_mode == item.stat().st_mode
        assert old.stat().st_ino != item.stat().st_ino
    assert marker.read_bytes() == (original / metadata.name / marker.name).read_bytes()
    assert reference.inspect(job).current == reference.Current.FOREIGN
    assert job.run("retry").returncode == 75
    assert marker.read_bytes() == (original / metadata.name / marker.name).read_bytes()
    with closing(connected(job)) as db:
        assert db.execute("SELECT * FROM attachment_seal").fetchall() == seals
        assert db.execute("SELECT * FROM attachment_active").fetchall() == []


def observer_scope(fixture):
    job = fixture.job("ordinary-mixed-tree")
    assert job.run("normal").returncode == 0
    plain = fixture.sandbox / "plain"
    plain.mkdir()
    for root in (plain, job.live):
        (root / ".git").mkdir()
        (root / ".git" / "different").write_bytes(os.fsencode(root))
        (root / ".gitignore").write_bytes(b"ordinary\n")
        (root / ".yeokchamignore").write_bytes(b"# inert\n\n")
        (root / "child").mkdir()
        (root / "child" / os.fsdecode(b"raw-\xff")).write_bytes(b"\x00\n")
        executable = root / "program"
        executable.write_bytes(b"x\n")
        executable.chmod(0o700)
        os.symlink(b"../opaque-\xff", os.fsencode(root / "link"))
    with observe_directory(os.fsencode(plain)) as detached:
        assert not isinstance(detached, ObservationRefused)
        ordinary = detached.snapshot
    assert reference.observe(job) == ordinary
    for relative in (".yeokchamignore", "child/.yeokcham-v2"):
        invalid = job.live / relative
        if relative == ".yeokchamignore":
            invalid.write_bytes(b"*.new\n")
        else:
            invalid.mkdir()
        try:
            reference.observe(job)
        except reference.Refused:
            pass
        else:
            raise AssertionError(f"attached observation admitted {relative}")
        if relative == ".yeokchamignore":
            assert invalid.read_bytes() == b"*.new\n"
            invalid.write_bytes(b"# inert\n\n")
        else:
            assert membership(invalid) == set()


def main(mode, base, library, handle):
    with TemporaryDirectory(dir=guard_root(Path(base))) as directory:
        scratch = Path(directory)
        fixture = reference.Fixture(scratch, Path(library), Path(handle))
        if mode == "red-sql":
            assert_sql_row_is_insufficient(fixture)
            return
        assert mode == "verify"
        shim = scratch / "commit_fault.so"
        compile_faults(shim)
        boundary_cases(fixture, shim)
        sync_faults(fixture, shim)
        root_uniqueness(fixture)
        identical_root_replacement(fixture)
        observer_scope(fixture)
        print(
            json.dumps(
                {
                    "sigkill_boundaries": len(BOUNDARIES),
                    "libc_sync_errors": 2,
                    "sql_negative": 1,
                    "placement_checks": 1,
                    "observer_checks": 3,
                }
            )
        )


if __name__ == "__main__":
    if sys.argv[1] == "child":
        child(*sys.argv[2:])
    else:
        main(*sys.argv[1:])
