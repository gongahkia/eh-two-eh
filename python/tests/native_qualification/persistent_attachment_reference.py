"""Disposable reference for absent-root attachment. No product writer."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from enum import StrEnum
from functools import cache
from pathlib import Path
from uuid import UUID

from attachment_probe import EMPTY, LOCATOR, META
from fresh_v2_probe import request_digest
from native_probe import Native, guard_root
from operation_vectors import REPO, SPACE, wire
from ownership_control_probe import binding as validate_binding
from ownership_control_probe import component as validate_component
from yeokcham import _observation_linux as linux
from yeokcham import codec, content, detached_schema
from yeokcham import observation as obs
from yeokcham.errors import ContentError
from yeokcham.identities import SnapshotId
from yeokcham.object_files import ObjectFiles, StoreError, check_runtime
from yeokcham.private_schema import schema_rows

PROFILE = "attached-reference-v1"
APPLICATION_ID = 0x594B5031
VERSION = 2
MARKER_PREFIX = b"YEOKCHAM-PY-PRIVATE\n2\nattached-reference-v1\n"
CLAIM_DOMAIN = b"yeokcham/space-attachment-claim/v1\0"
SEAL_DOMAIN = b"yeokcham/space-attachment-intent/v2\0"
MARKER_DOMAIN = b"yeokcham/space-attachment/v2\0"
META_B = META.encode()
LOCATOR_B = LOCATOR.encode()
OTHER = b"O" * 16
PEER = b"P" * 16
BOOT = UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()).bytes

EXTENSION = """
CREATE TABLE attachment_claim(
  id BLOB PRIMARY KEY CHECK(length(id)=32),
  space BLOB NOT NULL UNIQUE REFERENCES space(id),
  request BLOB NOT NULL CHECK(length(request) BETWEEN 1 AND 128),
  token BLOB NOT NULL UNIQUE CHECK(length(token)=16),
  parent BLOB NOT NULL CHECK(length(parent) BETWEEN 1 AND 16384),
  stage_parent BLOB NOT NULL CHECK(length(stage_parent) BETWEEN 1 AND 16384),
  leaf BLOB NOT NULL CHECK(length(leaf) BETWEEN 1 AND 255),
  state BLOB NOT NULL CHECK(length(state)=32),
  wire BLOB NOT NULL CHECK(length(wire) BETWEEN 1 AND 32768),
  UNIQUE(parent,leaf)
) STRICT;
CREATE TABLE attachment_seal(
  claim BLOB PRIMARY KEY REFERENCES attachment_claim(id),
  id BLOB NOT NULL UNIQUE CHECK(length(id)=32),
  root BLOB NOT NULL UNIQUE CHECK(length(root) BETWEEN 1 AND 256),
  meta BLOB NOT NULL UNIQUE CHECK(length(meta) BETWEEN 1 AND 256),
  marker_key BLOB NOT NULL UNIQUE CHECK(length(marker_key) BETWEEN 1 AND 256),
  marker BLOB NOT NULL CHECK(length(marker) BETWEEN 1 AND 192),
  UNIQUE(claim,id)
) STRICT;
CREATE TABLE attachment_active(
  claim BLOB PRIMARY KEY,
  seal BLOB NOT NULL,
  FOREIGN KEY(claim,seal) REFERENCES attachment_seal(claim,id)
) STRICT;
"""
for _name in ("attachment_claim", "attachment_seal", "attachment_active"):
    for _verb in ("UPDATE", "DELETE"):
        EXTENSION += (
            f"CREATE TRIGGER {_name}_{_verb.lower()} BEFORE {_verb} ON {_name} "
            "BEGIN SELECT RAISE(ABORT,'immutable attachment evidence'); END;\n"
        )
DDL = detached_schema.DDL.replace("'detached-pending-v1'", f"'{PROFILE}'") + EXTENSION


class Current(StrEnum):
    MISSING = "Missing"
    PENDING = "Pending"
    INCOMPLETE = "IncompleteStagedRoot"
    INSTALLED = "InstalledNotActivated"
    ACTIVE = "ActiveVerified"
    LOCATION = "ChangedLocation"
    FOREIGN = "ForeignOrSubstituted"
    UNCERTAIN = "UncertainDurability"
    RECOVERY = "RecoveryRequired"


@dataclass(frozen=True)
class Result:
    current: Current
    durability_known: bool = False


class Refused(Exception):
    def __init__(self, current=Current.RECOVERY):
        self.current = current
        super().__init__(current.value)


def digest(domain, value):
    return hashlib.sha256(domain + wire(value)).digest()


def require(condition, current=Current.FOREIGN):
    if not condition:
        raise Refused(current)


def raw(store, *, writable=False):
    path = store / "metadata.sqlite3"
    db = sqlite3.connect(
        path.as_uri() + ("?mode=rw&vfs=unix" if writable else "?mode=ro&vfs=unix"),
        uri=True,
        autocommit=True,
        timeout=5,
    )
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA recursive_triggers=ON")
    if writable:
        db.execute("PRAGMA synchronous=EXTRA")
    else:
        db.execute("PRAGMA query_only=ON")
    return db


def fd_names(fd, limit=8192):
    with (
        obs._fd(linux.open_at(fd, b".", linux.DIRECTORY)) as fresh,
        os.scandir(fresh) as entries,
    ):
        result = set()
        for entry in entries:
            result.add(os.fsencode(entry.name))
            require(len(result) <= limit)
    return result


def nkey(job, fd, *, boot=BOOT, mismatch=None):
    if mismatch == "handle-denied":
        raise Refused(Current.RECOVERY)
    report = subprocess.run(
        [job.handle, str(fd)],
        pass_fds=(fd,),
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    if report.returncode:
        raise Refused(Current.RECOVERY)
    mount, major, minor, kind, inode, opaque = report.stdout.split()
    info = os.fstat(fd)
    require(
        int(inode) == info.st_ino
        and (int(major), int(minor)) == (os.major(info.st_dev), os.minor(info.st_dev)),
        Current.RECOVERY,
    )
    mount_id = int(mount).to_bytes(8, "big")
    if mismatch == "mount":
        mount_id = bytes(8)
    return [
        0,
        boot,
        mount_id,
        int(major),
        int(minor),
        int(kind),
        77,
        bytes.fromhex(opaque),
    ]


@contextmanager
def anchor(job, path, mismatch=None):
    try:
        parts = obs._components(os.fsencode(path))
        with obs._binding(parts, frozenset()) as chain:
            keys = [
                nkey(
                    job,
                    fd,
                    boot=(bytes(16) if mismatch == "boot" else BOOT),
                    mismatch=mismatch,
                )
                for fd in chain[1:]
            ]
            require(all(k[1:5] == keys[0][1:5] for k in keys), Current.RECOVERY)
            yield chain[-1], [list(parts), keys]
    except obs._Refusal as exc:
        raise Refused(
            Current.LOCATION
            if exc.code in ("InvalidRoot", "Unstable")
            else Current.RECOVERY
        ) from exc


def slot(parent, name):
    try:
        return os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None


def claim_wire(job, parent, stage_parent):
    return [
        12,
        1,
        REPO,
        job.space,
        job.token,
        job.request,
        parent,
        job.leaf,
        stage_parent,
        EMPTY,
    ]


def marker_wire(job, seal_id):
    return wire([10, 2, REPO, job.space, job.token, seal_id])


def require_marker(raw_bytes, expected):
    actual = codec.decode(raw_bytes, max_bytes=192, max_items=7, max_depth=2)
    require(wire(actual) == raw_bytes == expected)


@cache
def expected_schema():
    with closing(sqlite3.connect(":memory:", autocommit=True)) as conn:
        conn.executescript(DDL)
        return schema_rows(conn)


def repo_proof(job, db):
    require(
        (job.store / "FORMAT").read_bytes()
        == MARKER_PREFIX + REPO.hex().encode() + b"\n",
        Current.RECOVERY,
    )
    require(
        db.execute("PRAGMA application_id").fetchone() == (APPLICATION_ID,),
        Current.RECOVERY,
    )
    require(
        db.execute("PRAGMA user_version").fetchone() == (VERSION,), Current.RECOVERY
    )
    require(schema_rows(db) == expected_schema(), Current.RECOVERY)
    require(
        db.execute("SELECT * FROM repository").fetchall() == [(1, REPO, PROFILE)],
        Current.RECOVERY,
    )


def select_claim(job, db):
    repo_proof(job, db)
    row = db.execute(
        "SELECT id,request,token,parent,stage_parent,state,wire,leaf FROM attachment_claim WHERE space=?",
        (job.space,),
    ).fetchone()
    if row is None:
        return None
    cid, request, token, parent, stage_parent, state, signed, leaf = row
    require(request == job.request and token == job.token, Current.RECOVERY)
    parent_binding = codec.decode(parent, max_bytes=16384, max_items=1024, max_depth=8)
    staged_binding = codec.decode(
        stage_parent, max_bytes=16384, max_items=1024, max_depth=8
    )
    validate_binding(parent_binding)
    validate_binding(staged_binding)
    shape = claim_wire(job, parent_binding, staged_binding)
    require(
        state == EMPTY
        and leaf == job.leaf
        and signed == wire(shape)
        and cid == digest(CLAIM_DOMAIN, shape),
        Current.RECOVERY,
    )
    return cid, parent, stage_parent


def select_seal(job, db, cid):
    row = db.execute(
        "SELECT id,root,meta,marker_key,marker FROM attachment_seal WHERE claim=?",
        (cid,),
    ).fetchone()
    if row:
        ident, root, _, _, marker_bytes = row
        require(
            ident == digest(SEAL_DOMAIN, [11, 2, cid, codec.decode(root)]),
            Current.RECOVERY,
        )
        require_marker(marker_bytes, marker_wire(job, ident))
    return row


def observe_marker(job, root):
    root_info = os.fstat(root)
    require(
        root_info.st_uid == os.geteuid() and stat.S_IMODE(root_info.st_mode) == 0o700
    )
    with (
        obs._fd(linux.open_at(root, META_B, linux.DIRECTORY)) as metadata,
        obs._fd(linux.open_at(metadata, LOCATOR_B, linux.PIN)) as pinned,
    ):
        info = os.fstat(pinned)
        directory = os.fstat(metadata)
        require(
            directory.st_uid == os.geteuid()
            and stat.S_IMODE(directory.st_mode) == 0o700
        )
        require(fd_names(metadata, 2) == {LOCATOR_B})
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o400
        )
        with (
            obs._fd(linux.open_at(metadata, LOCATOR_B, linux.REGULAR)) as file,
        ):
            initial = obs._stamp(os.fstat(file))
            require(initial == obs._stamp(info))
            marker_bytes = os.read(file, 193)
            require(len(marker_bytes) <= 192)
            root_id, meta_id, file_id = (nkey(job, d) for d in (root, metadata, file))
            require(
                all(k[1:5] == root_id[1:5] for k in (meta_id, file_id)),
                Current.RECOVERY,
            )
            with (
                obs._fd(linux.open_at(root, META_B, linux.DIRECTORY)) as live_meta,
                obs._fd(linux.open_at(live_meta, LOCATOR_B, linux.PIN)) as live_file,
            ):
                require(
                    nkey(job, live_meta) == meta_id and nkey(job, live_file) == file_id
                )
                require(
                    obs._stamp(os.fstat(live_file)) == initial
                    and fd_names(live_meta, 2) == {LOCATOR_B}
                )
            return wire(root_id), wire(meta_id), wire(file_id), marker_bytes, initial


def evidence(job, parent, name, seal, *, empty):
    try:
        with obs._fd(linux.open_at(parent, name, linux.DIRECTORY)) as root:
            found = observe_marker(job, root)
            require(found[:4] == seal[1:])
            if empty:
                require(fd_names(root, 1) == {META_B})
            return found
    except (OSError, ValueError, ContentError) as exc:
        raise Refused(Current.FOREIGN) from exc


def classify(job, installed_parent, staging_parent, seal, active):
    live = slot(installed_parent, job.leaf)
    staged = slot(staging_parent, job.stage_name)
    if live is not None:
        require(seal is not None and staged is None)
        evidence(job, installed_parent, job.leaf, seal, empty=not active)
        return Result(Current.ACTIVE, True) if active else Result(Current.INSTALLED)
    if active or (seal is not None and staged is None):
        return Result(Current.LOCATION)
    if staged is None:
        return Result(Current.PENDING)
    if seal is None:
        return Result(Current.INCOMPLETE)
    evidence(job, staging_parent, job.stage_name, seal, empty=True)
    return Result(Current.PENDING, True)


def inspect(job, *, mismatch=None, uncertain=False):
    try:
        with closing(raw(job.store)) as db:
            db.execute("BEGIN")
            claim = select_claim(job, db)
            if claim is None:
                return Result(Current.MISSING)
            cid, parent_ref, stage_ref = claim
            seal = select_seal(job, db, cid)
            active = db.execute(
                "SELECT seal FROM attachment_active WHERE claim=?", (cid,)
            ).fetchone()
            if active:
                require(seal is not None and active == (seal[0],), Current.RECOVERY)
        with (
            anchor(job, job.parent, mismatch) as (parent, pb),
            anchor(job, job.staging) as (stage, sb),
        ):
            if wire(pb) != parent_ref:
                raise Refused(Current.RECOVERY if mismatch else Current.LOCATION)
            require(wire(sb) == stage_ref, Current.LOCATION)
            result = classify(job, parent, stage, seal, active is not None)
            with anchor(job, job.parent) as (_, again):
                require(wire(again) == parent_ref, Current.LOCATION)
            if uncertain and result.current == Current.INSTALLED:
                return Result(Current.UNCERTAIN)
            return result
    except Refused as error:
        return Result(error.current)
    except (ContentError, OSError, sqlite3.Error, ValueError):
        return Result(Current.RECOVERY)


def stop(boundary, run):
    if boundary == run:
        os._exit(73)


def synced_attachment(job, parent, name, seal):
    with (
        obs._fd(linux.open_at(parent, name, linux.DIRECTORY)) as root,
        obs._fd(linux.open_at(root, META_B, linux.DIRECTORY)) as metadata,
        obs._fd(linux.open_at(metadata, LOCATOR_B, linux.REGULAR)) as marker_file,
    ):
        current = (
            wire(nkey(job, root)),
            wire(nkey(job, metadata)),
            wire(nkey(job, marker_file)),
            os.read(marker_file, 193),
        )
        require(current == seal[1:])
        for fd in (marker_file, metadata, root):
            os.fsync(fd)


def placement_guard(job, pb, sb):
    # One configured parent and one configured private staging parent.
    # Compare native ancestry as well as checking the admitted mount via openat2.
    left, right = pb[1], sb[1]
    require(left[-1] not in right and right[-1] not in left, Current.RECOVERY)
    require(left[0][1:5] == right[0][1:5], Current.RECOVERY)
    with anchor(job, job.store.parent) as (_, store_ancestors):
        require(left[-1] not in store_ancestors[1], Current.RECOVERY)


def private_stage(job, stage, cid, run):
    os.mkdir(job.stage_name, mode=0o700, dir_fd=stage)
    stop("stage-created", run)
    with obs._fd(linux.open_at(stage, job.stage_name, linux.DIRECTORY)) as root:
        native = nkey(job, root)
        ident = digest(SEAL_DOMAIN, [11, 2, cid, native])
        marker_bytes = marker_wire(job, ident)
        os.mkdir(META_B, mode=0o700, dir_fd=root)
        with obs._fd(linux.open_at(root, META_B, linux.DIRECTORY)) as metadata:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
            with obs._fd(os.open(LOCATOR_B, flags, 0o400, dir_fd=metadata)) as entry:
                require(os.write(entry, marker_bytes) == len(marker_bytes))
                stop("marker-created", run)
                os.fsync(entry)
            os.fsync(metadata)
        os.fsync(root)
        os.fsync(stage)
        found = observe_marker(job, root)
        require(
            found[0] == wire(native)
            and found[3] == marker_bytes
            and fd_names(root, 1) == {META_B}
        )
    stop("stage-synced", run)
    return ident, *found[:4]


def proceed_wait():
    print("ready", flush=True)
    require(sys.stdin.readline() == "go\n", Current.RECOVERY)


def api(job, run):
    validate_component(job.leaf)
    # This adapter is only called in a worker tied to a fresh Fixture sentinel.
    with closing(raw(job.store, writable=True)) as db:
        claim = select_claim(job, db)
    with (
        anchor(job, job.parent) as (parent, pb),
        anchor(job, job.staging) as (stage, sb),
    ):
        placement_guard(job, pb, sb)
        for fd in (parent, stage):
            info = os.fstat(fd)
            require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)
        if claim is None:
            require(
                slot(parent, job.leaf) is None and slot(stage, job.stage_name) is None
            )
            shape = claim_wire(job, pb, sb)
            cid = digest(CLAIM_DOMAIN, shape)
            with ObjectFilesContext(job.store) as files, files.locked("publication"):
                content.Verifier(files.read).snapshot(
                    SnapshotId(EMPTY), max_file_bytes=0
                )
                with closing(raw(job.store, writable=True)) as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute(
                        "INSERT INTO attachment_claim VALUES(?,?,?,?,?,?,?,?,?)",
                        (
                            cid,
                            job.space,
                            job.request,
                            job.token,
                            wire(pb),
                            wire(sb),
                            job.leaf,
                            EMPTY,
                            wire(shape),
                        ),
                    )
                    stop("before-claim", run)
                    db.execute("COMMIT")
            stop("claim-committed", run)
        else:
            cid, parent_ref, stage_ref = claim
            require(wire(pb) == parent_ref and wire(sb) == stage_ref, Current.LOCATION)
        with closing(raw(job.store, writable=True)) as db:
            seal = select_seal(job, db, cid)
            active = db.execute(
                "SELECT seal FROM attachment_active WHERE claim=?", (cid,)
            ).fetchone()
        status = classify(job, parent, stage, seal, active is not None)
        if status.current == Current.ACTIVE:
            with anchor(job, job.parent) as (_, again):
                require(again == pb, Current.LOCATION)
            return
        require(status.current in (Current.PENDING, Current.INSTALLED), status.current)
        if seal is None:
            seal = private_stage(job, stage, cid, run)
            with closing(raw(job.store, writable=True)) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "INSERT INTO attachment_seal VALUES(?,?,?,?,?,?)", (cid, *seal)
                )
                db.execute("COMMIT")
        if status.current == Current.PENDING:
            evidence(job, stage, job.stage_name, seal, empty=True)
            stop("before-publication", run)
            if run == "wait":
                proceed_wait()
            with (
                anchor(job, job.parent) as (_, again),
                anchor(job, job.staging) as (_, stage_again),
            ):
                require(again == pb and stage_again == sb, Current.LOCATION)
            if run == "precheck-wait":
                proceed_wait()
            try:
                Native(job.library).move(stage, job.stage_name, parent, job.leaf)
            except OSError as exc:
                raise Refused(
                    Current.FOREIGN if exc.errno == errno.EEXIST else Current.RECOVERY
                ) from exc
            stop("published", run)
        synced_attachment(job, parent, job.leaf, seal)
        if run == "sync-error":
            # Deterministic parent-fsync boundary injection, before success.
            raise OSError(errno.EIO, "injected parent fsync")
        os.fsync(stage)
        os.fsync(parent)
        stop("parents-synced", run)
        if run == "before-activation-wait":
            proceed_wait()
        with (
            anchor(job, job.parent) as (installed_parent, again),
            anchor(job, job.staging) as (staging, stage_again),
        ):
            require(again == pb and stage_again == sb, Current.LOCATION)
            require(slot(staging, job.stage_name) is None)
            evidence(job, installed_parent, job.leaf, seal, empty=True)
            with closing(raw(job.store, writable=True)) as db:
                db.execute("BEGIN IMMEDIATE")
                require(
                    select_claim(job, db) is not None
                    and select_seal(job, db, cid) == seal,
                    Current.RECOVERY,
                )
                db.execute("INSERT INTO attachment_active VALUES(?,?)", (cid, seal[0]))
                stop("activation-rollback", run)
                db.execute("COMMIT")
                stop("activation-committed", run)
    require(inspect(job).current == Current.ACTIVE, Current.RECOVERY)
    with anchor(job, job.parent) as (verified, final):
        require(final == pb, Current.LOCATION)
        evidence(job, verified, job.leaf, seal, empty=True)


class OwnerScan(obs._Scan):
    def _names(self, fd, path):
        if path:
            return super()._names(fd, path)
        names = fd_names(fd, self.limits.entries)
        require(META_B in names)
        names.remove(META_B)
        obs._reserved(names, path)
        require(all(obs._valid_name(n, obs._name_max(fd, ())) for n in names))
        self.entries += len(names)
        self.path_bytes += sum(map(len, names))
        require(
            self.entries <= self.limits.entries
            and self.path_bytes <= self.limits.path_bytes
        )
        return tuple(sorted(names))


def observe(job, *, between=None):
    try:
        with closing(raw(job.store)) as db:
            db.execute("BEGIN")
            claim = select_claim(job, db)
            require(claim is not None, Current.RECOVERY)
            cid, expected_parent, stage_ref = claim
            seal = select_seal(job, db, cid)
            require(
                seal
                and db.execute(
                    "SELECT seal FROM attachment_active WHERE claim=?", (cid,)
                ).fetchone()
                == (seal[0],),
                Current.RECOVERY,
            )
        with (
            anchor(job, job.parent) as (parent, ancestry),
            obs._fd(linux.open_at(parent, job.leaf, linux.DIRECTORY)) as root,
            obs._fd(os.open("/", linux.DIRECTORY)) as system,
            obs._spool(system, obs.DEFAULT_LIMITS) as spool,
        ):
            require(wire(ancestry) == expected_parent, Current.LOCATION)
            original = observe_marker(job, root)
            require(original[:4] == seal[1:])
            protected_paths = (
                job.store,
                job.store / "objects",
                job.store / "locks",
                job.staging,
            )
            protected = frozenset(
                obs._stamp(p.stat()).identity for p in protected_paths
            )
            scan = OwnerScan(spool, os.fstat(root).st_dev, protected)
            state = scan.snapshot(root)
            content.Verifier(spool.get).snapshot(state, max_file_bytes=0)
            if between:
                between()
            require(observe_marker(job, root) == original)
            scan.recheck(root)
            require(observe_marker(job, root) == original)
            with anchor(job, job.parent) as (fresh_parent, current):
                require(wire(current) == expected_parent, Current.LOCATION)
                require(
                    evidence(job, fresh_parent, job.leaf, seal, empty=False) == original
                )
            with anchor(job, job.staging) as (_, cur_stage):
                require(wire(cur_stage) == stage_ref, Current.LOCATION)
            return state
    except (OSError, obs._Refusal, ContentError) as exc:
        raise Refused() from exc


@contextmanager
def ObjectFilesContext(path):
    files = ObjectFiles(path, lambda _: None, 1)
    try:
        yield files
    finally:
        files.close()


def stash(store, body=None):
    with ObjectFilesContext(store) as files, files.locked("publication"):

        def put(identity, raw_data):
            files.put(identity, len(raw_data), [raw_data])

        if body is None:
            entries = []
        else:
            value = content.write_content([body], put)
            entries = [content.File(b"f", content.Mode.REGULAR, value)]
        tree_raw = content.encode_tree(entries)
        tree = codec.object_id(tree_raw)
        put(tree, tree_raw)
        root_raw = content.encode_snapshot(content.TreeId(tree.raw))
        snapshot = codec.object_id(root_raw)
        put(snapshot, root_raw)
        content.Verifier(files.read).snapshot(
            SnapshotId(snapshot.raw), max_file_bytes=0
        )
        return snapshot.raw


def save(db, space, snapshot, request):
    version, parent, sequence = db.execute(
        "SELECT version,cursor,next_seq FROM space WHERE id=?", (space,)
    ).fetchone()
    db.execute("BEGIN IMMEDIATE")
    original = request_digest(space, version, parent, snapshot)
    db.execute(
        "INSERT INTO save_request VALUES(?,?,?,?,?,?,'pending',NULL,NULL,NULL)",
        (space, request, original, version, parent, snapshot),
    )
    db.execute("INSERT INTO root VALUES(?,?,?)", (space, request, snapshot))
    db.execute("COMMIT")
    db.execute("BEGIN IMMEDIATE")
    db.execute(
        "UPDATE save_request SET state='completed',changed=1,result_seq=?,result_version=? WHERE space=? AND key=?",
        (sequence, version + 1, space, request),
    )
    db.execute("COMMIT")


def history(db, space):
    queries = (
        "SELECT * FROM space WHERE id=?",
        "SELECT * FROM save WHERE space=? ORDER BY seq",
        "SELECT * FROM save_request WHERE space=? ORDER BY key",
        "SELECT * FROM root WHERE space=? ORDER BY key",
        "SELECT * FROM restore_draft WHERE space=? ORDER BY key",
    )
    return [db.execute(sql, (space,)).fetchall() for sql in queries]


@dataclass(frozen=True)
class Job:
    parent: Path
    staging: Path
    store: Path
    token: bytes
    space: bytes
    library: Path
    handle: Path
    sandbox: Path
    request: bytes
    leaf: bytes = b"root"

    @property
    def stage_name(self):
        return self.token.hex().encode()

    @property
    def stage(self):
        return self.staging / self.stage_name.decode()

    @property
    def live(self):
        return self.parent / os.fsdecode(self.leaf)

    def command(self, run):
        data = [
            *(str(path) for path in (self.parent, self.staging, self.store)),
            self.token.hex(),
            self.space.hex(),
            self.request.hex(),
            self.leaf.hex(),
            *(str(path) for path in (self.library, self.handle, self.sandbox)),
        ]
        return [sys.executable, "-B", __file__, run, json.dumps(data)]

    @contextmanager
    def child(self, run):
        with subprocess.Popen(
            self.command(run),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as proc:
            try:
                yield proc
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate(timeout=10)

    def run(self, run):
        return subprocess.run(
            self.command(run), check=False, capture_output=True, timeout=25
        )


class Fixture:
    def __init__(self, sandbox, library, handle):
        self.sandbox = guard_root(sandbox)
        self.library, self.handle = library, handle
        (sandbox / "attachment-reference-only").write_bytes(
            b"disposable attachment reference"
        )

    def make(self, name, shared_parent=None, shared_store=None, space=SPACE):
        base = self.sandbox / name
        base.mkdir()
        parent = shared_parent or base / "parent"
        staging = base / "staging"
        store = shared_store or base / "store"
        if shared_parent is None:
            parent.mkdir(mode=0o700)
        staging.mkdir(mode=0o700)
        if shared_store is None:
            store.mkdir(mode=0o700)
            for leaf in ("objects", "locks"):
                (store / leaf).mkdir(mode=0o700)
            (store / "locks" / "publication").touch(mode=0o600)
            check_runtime(store)
            with closing(
                sqlite3.connect(store / "metadata.sqlite3", autocommit=True)
            ) as conn:
                conn.executescript(DDL)
                conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
                conn.execute(f"PRAGMA user_version={VERSION}")
                conn.execute("INSERT INTO repository VALUES(1,?,?)", (REPO, PROFILE))
                conn.executemany(
                    "INSERT INTO space(id) VALUES(?)",
                    [(x,) for x in (SPACE, OTHER, PEER)],
                )
            (store / "metadata.sqlite3").chmod(0o600)
            (store / "FORMAT").write_bytes(MARKER_PREFIX + REPO.hex().encode() + b"\n")
            (store / "FORMAT").chmod(0o400)
            require(stash(store) == EMPTY)
        return Job(
            parent,
            staging,
            store,
            os.urandom(16),
            space,
            self.library,
            self.handle,
            self.sandbox,
            os.urandom(24),
        )

    def job(self, name):
        return self.make(name)

    def pair(self, name, shared_store):
        first = self.make(name)
        second = self.make(
            name + "-peer", first.parent, first.store if shared_store else None, OTHER
        )
        return first, second

    def same_space(self, name):
        first = self.make(name)
        second = self.make(name + "-peer", shared_store=first.store)
        historical = stash(first.store, b"historical before attachment")
        with closing(raw(first.store, writable=True)) as db:
            save(db, SPACE, historical, b"history")
            payload = wire([9, 1, REPO, SPACE, 1, 0, 1, historical, 0, historical])
            ident = hashlib.sha256(b"yeokcham/restore-draft/v1\0" + payload).digest()
            db.execute(
                "INSERT INTO restore_draft VALUES(?,?,?,?,?,?,?,?,?,?)",
                (ident, SPACE, b"draft", 1, 0, 1, historical, 0, historical, payload),
            )
            self.old = history(db, SPACE)
        return first, second

    def unrelated_save(self, job):
        current = stash(job.store, b"parallel while attachment pending")
        with closing(raw(job.store, writable=True)) as db:
            assert db.execute("SELECT count(*) FROM attachment_claim").fetchone() == (
                1,
            )
            assert db.execute("SELECT count(*) FROM attachment_active").fetchone() == (
                0,
            )
            save(db, PEER, current, b"parallel")
            assert db.execute(
                "SELECT cursor FROM space WHERE id=?", (PEER,)
            ).fetchone() == (0,)

    def history_unchanged(self, job):
        with closing(raw(job.store)) as db:
            assert history(db, SPACE) == self.old
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def canonical_vectors():
    home = [0, bytes(16), bytes(8), 0, 1, 2, 77, b"h" * 20]
    leaf = [0, bytes(16), bytes(8), 0, 1, 2, 77, b"x" * 20]
    parent = [[b"a"], [home, leaf]]
    value = [12, 1, REPO, SPACE, bytes(16), b"k", parent, b"root", parent, bytes(32)]
    validate_binding(parent)
    node = "880050" + "00" * 16 + "48" + "00" * 8 + "000102184d54"
    parent = "8281416182" + node + "68" * 20 + node + "78" * 20
    expected = bytes.fromhex(
        "8a0c015820"
        + "72" * 32
        + "50"
        + "77" * 16
        + "50"
        + "00" * 16
        + "416b"
        + parent
        + "44726f6f74"
        + parent
        + "5820"
        + "00" * 32
    )
    assert wire(value) == codec.encode(value) == expected
    claim = digest(CLAIM_DOMAIN, value)
    seal = [11, 2, claim, [0, bytes(16), bytes(8), 0, 1, 2, 77, b"y" * 20]]
    native = "880050" + "00" * 16 + "48" + "00" * 8 + "000102184d54" + "79" * 20
    assert wire(seal) == bytes.fromhex("840b025820" + claim.hex() + native)
    seal_id = digest(SEAL_DOMAIN, seal)
    marker_bytes = bytes.fromhex(
        "860a025820"
        + "72" * 32
        + "50"
        + "77" * 16
        + "50"
        + "00" * 16
        + "5820"
        + seal_id.hex()
    )
    assert marker_bytes == codec.encode([10, 2, REPO, SPACE, bytes(16), seal_id])
    require_marker(marker_bytes, marker_bytes)
    for invalid in (
        marker_bytes[:-1],
        marker_bytes + b"\x00",
        marker_bytes[:2] + b"\x01" + marker_bytes[3:],
    ):
        try:
            require_marker(invalid, marker_bytes)
        except (Refused, ContentError):
            continue
        raise AssertionError("malformed marker accepted")
    print(
        json.dumps(
            {
                "vector_claim": claim.hex(),
                "vector_seal": seal_id.hex(),
                "vector_marker": hashlib.sha256(
                    MARKER_DOMAIN + marker_bytes
                ).hexdigest(),
            }
        )
    )


def sql_negatives(fixture):
    job = fixture.job("sql")
    result = job.run("before-publication")
    assert result.returncode == 73, result.stderr
    with closing(raw(job.store, writable=True)) as db:
        pending = db.execute("SELECT id FROM attachment_claim").fetchone()[0]
        seal = db.execute("SELECT id FROM attachment_seal").fetchone()[0]
        bad = [
            ("UPDATE attachment_claim SET token=zeroblob(16)", ()),
            ("DELETE FROM attachment_claim", ()),
            ("UPDATE attachment_seal SET marker=x'01'", ()),
            ("DELETE FROM attachment_seal", ()),
            ("INSERT INTO attachment_active VALUES(?,?)", (pending, bytes(32))),
            ("INSERT INTO attachment_active VALUES(?,?)", (bytes(32), seal)),
            (
                "INSERT INTO attachment_seal SELECT zeroblob(32),id,root,meta,marker_key,marker FROM attachment_seal",
                (),
            ),
            (
                "INSERT OR REPLACE INTO attachment_claim SELECT * FROM attachment_claim",
                (),
            ),
        ]
        for sql, args in bad:
            try:
                db.execute(sql, args)
            except sqlite3.IntegrityError:
                pass
            else:
                raise AssertionError(sql)
        assert db.execute("SELECT count(*) FROM attachment_active").fetchone() == (0,)
        # Demonstrate the physical gate independently of valid SQL edges.
        db.execute("INSERT INTO attachment_active VALUES(?,?)", (pending, seal))
        assert inspect(job).current == Current.LOCATION
        for query in (
            "UPDATE attachment_active SET seal=zeroblob(32)",
            "DELETE FROM attachment_active",
        ):
            try:
                db.execute(query)
            except sqlite3.IntegrityError:
                pass
            else:
                raise AssertionError(query)
        return len(bad) + 2


def main():
    run, payload = sys.argv[1:]
    parent, staging, store, token, space, request, leaf, library, handle, sandbox = (
        json.loads(payload)
    )
    base = guard_root(Path(sandbox))
    assert (
        base / "attachment-reference-only"
    ).read_bytes() == b"disposable attachment reference"
    for path in (parent, staging, store):
        assert Path(path).is_relative_to(base)
    job = Job(
        Path(parent),
        Path(staging),
        Path(store),
        bytes.fromhex(token),
        bytes.fromhex(space),
        Path(library),
        Path(handle),
        base,
        bytes.fromhex(request),
        bytes.fromhex(leaf),
    )
    if run == "wrong-token":
        job = replace(job, token=bytes(16))
    if run == "wrong-key":
        job = replace(job, request=b"different-key")
    try:
        with (
            ObjectFilesContext(job.store) as files,
            files.locked("workspace-" + job.space.hex(), exclusive=True),
        ):
            api(job, run)
    except (Refused, StoreError, ContentError, sqlite3.IntegrityError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(75)
    except OSError as exc:
        if run != "sync-error":
            raise
        print(exc, file=sys.stderr)
        sys.exit(74)


if __name__ == "__main__":
    main()
