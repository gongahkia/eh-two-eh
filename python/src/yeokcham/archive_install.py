"""Install verified private Saves and an optional governed checkpoint."""

import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, closing, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from . import _observation_linux as linux
from . import (
    archive_workflow_schema,
    governed_workflow_schema,
    review_composed_schema,
    review_workflow_schema,
)
from .archive_coverage import ArchivedSave, ArchiveHistory, CiphertextId
from .archive_receipt import ArchiveCompletion, _recover_archive
from .attachment_writer import _RENAME_NOREPLACE
from .authority_bundle import AuthorityBundle, EpochId
from .detached_store import DetachedStore, SpaceState
from .errors import Code, require
from .governed_workflow_store import GovernedWorkflowReader, GovernedWorkflowStore
from .identities import CaptureId, RecordId, RepositoryId, SnapshotId, WorkspaceId
from .object_files import StoreError, check_runtime, checked_path
from .observation import _binding, _components, _fd, _recheck_binding
from .private_schema import APPLICATION_ID, schema_rows
from .private_store import CaptureResult, _arguments
from .reference_history import (
    HistoryControl,
    HistoryGraph,
    HistoryHeader,
    Resolver,
    verify_header,
    verify_incremental_content,
)
from .reference_history_db import control_at, head_set, load_graph
from .reference_workflow_store import _accepted, _authority


@dataclass(frozen=True)
class ArchivedPeerHistory:
    header: HistoryHeader
    fetch: Resolver
    root: bytes
    record: RecordId
    epoch: EpochId
    policy: RecordId


@dataclass(frozen=True)
class _SaveRequest:
    before: SpaceState
    key: bytes
    snapshot: SnapshotId
    result: CaptureResult | None


@dataclass(frozen=True)
class _ArchivedDraft:
    before: SpaceState
    key: bytes
    identity: bytes
    wire: bytes
    source: SnapshotId
    target: CaptureId
    target_state: SnapshotId
    closed: bool


@dataclass(frozen=True)
class _History:
    states: tuple[SpaceState, ...]
    requests: tuple[_SaveRequest, ...]
    drafts: tuple[_ArchivedDraft, ...]


def _drafts(db: sqlite3.Connection) -> tuple[_ArchivedDraft, ...]:
    rows = db.execute(
        """SELECT d.space,d.key,d.id,d.wire,d.expected_version,d.source_seq,
                  d.expected_next,d.source_state,d.target_seq,d.target_state,
                  c.draft IS NOT NULL
           FROM restore_draft d LEFT JOIN draft_close c ON c.draft=d.id
           ORDER BY d.space,d.key LIMIT 16385"""
    ).fetchall()
    require(len(rows) <= 16384, Code.RESOURCE_LIMIT, "archive draft count")
    drafts = []
    for (
        raw,
        key,
        identity,
        wire,
        version,
        seq,
        next_seq,
        source,
        target,
        target_state,
        closed,
    ) in rows:
        space = WorkspaceId(raw)
        drafts.append(
            _ArchivedDraft(
                SpaceState(space, version, CaptureId(space, seq), next_seq),
                key,
                identity,
                wire,
                SnapshotId(source),
                CaptureId(space, target),
                SnapshotId(target_state),
                bool(closed),
            )
        )
    return tuple(drafts)


def _install_drafts(store: DetachedStore, drafts: list[_ArchivedDraft]) -> None:
    for saved in drafts:
        draft = store.create_draft(saved.before, saved.target, key=saved.key)
        require(
            (draft.identity, draft.wire, draft.source.snapshot, draft.target.snapshot)
            == (saved.identity, saved.wire, saved.source, saved.target_state),
            Code.INTEGRITY,
            "installed draft receipt differs",
        )
        if saved.closed:
            store.close_draft(saved.before.workspace, saved.key)


def _history(db: sqlite3.Connection, expected: ArchiveHistory) -> _History:
    spaces = []
    requests = []
    saves = []
    save_rows = []
    covered = {item.state for item in expected.saves}
    rows = db.execute(
        "SELECT id,version,cursor,next_seq FROM space ORDER BY id LIMIT 4097"
    ).fetchall()
    require(len(rows) <= 4096, Code.RESOURCE_LIMIT, "archive Space count")
    count = db.execute("SELECT count(*) FROM save_request").fetchone()[0]
    require(count <= 16384, Code.RESOURCE_LIMIT, "archive Save request count")
    for raw, version, cursor, next_seq in rows:
        space = WorkspaceId(raw)
        state = SpaceState(space, 0, None, 0)
        current = None
        for (
            key,
            digest,
            before,
            parent,
            snapshot,
            phase,
            changed,
            seq,
            result,
        ) in db.execute(
            """
            SELECT key,digest,expected_version,parent,snapshot,state,changed,result_seq,result_version
            FROM save_request WHERE space=? ORDER BY expected_version,changed,key
            """,
            (raw,),
        ):
            snapshot = SnapshotId(snapshot)
            parent_seq = None if state.cursor is None else state.cursor.sequence
            require(
                (before, parent) == (state.version, parent_seq)
                and digest == _arguments(space, state.version, parent_seq, snapshot),
                Code.UNSUPPORTED,
                "archive Save request has a nonlinear preimage",
            )
            if phase == "pending":
                require(
                    snapshot in covered,
                    Code.UNSUPPORTED,
                    "pending Save State is outside verified archive coverage",
                )
                requests.append(_SaveRequest(state, key, snapshot, None))
                continue
            advances = current != snapshot
            sequence = state.next_sequence if advances else parent_seq
            require(
                phase == "completed"
                and sequence is not None
                and (changed, seq, result)
                == (int(advances), sequence, state.version + int(advances)),
                Code.UNSUPPORTED,
                "archive contains a nonlinear Save request",
            )
            assert sequence is not None
            capture = CaptureId(space, sequence)
            requests.append(
                _SaveRequest(
                    state,
                    key,
                    snapshot,
                    CaptureResult(capture, snapshot, result, advances),
                )
            )
            if advances:
                saves.append(ArchivedSave(capture, snapshot))
                save_rows.append((raw, sequence, parent_seq, snapshot.raw, key))
                current = snapshot
                state = SpaceState(space, result, capture, sequence + 1)
        require(
            (
                state.version,
                None if state.cursor is None else state.cursor.sequence,
                state.next_sequence,
            )
            == (version, cursor, next_seq),
            Code.UNSUPPORTED,
            "archive Space has a cursor transition outside linear Saves",
        )
        spaces.append(state)
    require(
        len(requests) == count and tuple(saves) == expected.saves,
        Code.INTEGRITY,
        "archive metadata Save projection differs from its verified history",
    )
    require(
        db.execute(
            "SELECT space,seq,parent,snapshot,key FROM save ORDER BY space,seq LIMIT ?",
            (len(expected.saves) + 1,),
        ).fetchall()
        == save_rows,
        Code.INTEGRITY,
        "archive Save ancestry or original request keys differ",
    )
    require(
        db.execute(
            "SELECT space,key,snapshot FROM root ORDER BY space,key LIMIT ?",
            (count + 1,),
        ).fetchall()
        == sorted(
            (item.before.workspace.raw, item.key, item.snapshot.raw)
            for item in requests
        ),
        Code.INTEGRITY,
        "archive Save request roots differ",
    )
    return _History(tuple(spaces), tuple(requests), _drafts(db))


def _verify_peer(
    db: sqlite3.Connection,
    repo: RepositoryId,
    peer: ArchivedPeerHistory,
) -> tuple[HistoryGraph, AuthorityBundle]:
    def control(identity: RecordId, accepted: bool) -> HistoryControl:
        return control_at(db, identity, accepted, peer=True, composed=True)

    graph, trust = verify_header(
        peer.header,
        repository=repo,
        root=peer.root,
        current=peer.record,
        epoch=peer.epoch,
        policy=peer.policy,
        incremental=True,
        retained=control,
    )
    current = _accepted(db, repo)
    authority = _authority(db, repo)
    require(
        current.record == peer.record
        and graph.accepted[peer.record] == current.state
        and authority is not None
        and authority.bundle.trusted_root == peer.root
        and authority.records == peer.header.authority,
        Code.INTEGRITY,
        "archive and governed checkpoint select different history or authority",
    )
    heads = head_set(db, current.record, peer=True)
    require(
        heads == peer.header.checkpoint.heads
        and graph
        == load_graph(
            db, repo, heads, peer=True, composed=True, incremental=True, reviewed=True
        ),
        Code.INTEGRITY,
        "archived accepted graph differs from the checkpoint",
    )
    governance = peer.header.governance
    assert governance is not None
    require(
        tuple(
            db.execute("SELECT wire,signature FROM workflow_policy ORDER BY generation")
        )
        == governance.policies
        and tuple(
            (RecordId(record), proof)
            for record, proof in db.execute(
                "SELECT record,proof FROM workflow_review_receipt ORDER BY record"
            )
        )
        == governance.receipts,
        Code.INTEGRITY,
        "archived review evidence differs from the checkpoint",
    )
    return graph, trust


def _read_image(
    raw: bytes,
    repo: RepositoryId,
    expected: ArchiveHistory,
    peer: ArchivedPeerHistory | None = None,
) -> _History:
    profiles = {
        module.PROFILE: module.expected_schema
        for module in (
            archive_workflow_schema,
            governed_workflow_schema,
            review_workflow_schema,
            review_composed_schema,
        )
    }
    with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
        db.deserialize(raw)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        require(
            db.execute("PRAGMA application_id").fetchone() == (APPLICATION_ID,)
            and db.execute("PRAGMA user_version").fetchone() == (2,),
            Code.UNSUPPORTED,
            "archive is not a qualified SQLite image",
        )
        found = db.execute("SELECT singleton,id,profile FROM repository").fetchall()
        require(
            len(found) == 1
            and found[0][:2] == (1, repo.raw)
            and found[0][2] in profiles
            and tuple(schema_rows(db)) == profiles[found[0][2]](),
            Code.UNSUPPORTED,
            "archive SQLite profile or repository differs",
        )
        require(
            db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            and db.execute("PRAGMA foreign_key_check").fetchone() is None,
            Code.INTEGRITY,
            "archive SQLite image is inconsistent",
        )
        require(
            db.execute("SELECT 1 FROM restore_active_owner LIMIT 1").fetchone() is None,
            Code.UNSUPPORTED,
            "archive has an active in-place restore",
        )
        if peer is not None:
            require(
                found[0][2] == governed_workflow_schema.PROFILE,
                Code.UNSUPPORTED,
                "governed recovery requires a governed archive image",
            )
            _verify_peer(db, repo, peer)
        return _history(db, expected)


def install_archive_history(
    destination: Path,
    *,
    expected_completion: ArchiveCompletion,
    trusted_receipt_key: bytes,
    signature: bytes,
    recovery_key: bytes,
    wrapped_key: bytes,
    expected: ArchiveHistory,
    encrypted_manifest: bytes,
    read: Callable[[CiphertextId], bytes | None],
    peer: ArchivedPeerHistory | None = None,
) -> None:
    """Recover private Saves, optionally alongside the same governed checkpoint."""
    destination = checked_path(destination)
    check_runtime(destination)
    repository = expected_completion.scope.repository
    _, objects, image = _recover_archive(
        expected_completion=expected_completion,
        trusted_receipt_key=trusted_receipt_key,
        signature=signature,
        recovery_key=recovery_key,
        wrapped_key=wrapped_key,
        expected=expected,
        encrypted_manifest=encrypted_manifest,
        read=read,
    )
    try:
        history = _read_image(image, repository, expected, peer)
    except sqlite3.Error as error:
        raise StoreError("InvalidStore", "invalid archived SQLite image") from error

    def verify(store: DetachedStore) -> None:
        with store._reader():
            verified = None
            with store._connection() as db:
                require(
                    _history(db, expected) == history,
                    Code.INTEGRITY,
                    "installed archive history differs",
                )
                for draft in history.drafts:
                    store._draft(db, draft.before.workspace, draft.key)
                if peer is not None:
                    verified = _verify_peer(db, repository, peer)
            if verified is not None:
                graph, trust = verified
                verify_incremental_content(graph, store._files.read, lambda *_: None)
                graph.verify_records(trust, store._files.read, incremental=True)
            for root in {item.state for item in expected.saves}:
                store._verify(root)
            store._files.check_binding()

    def bind() -> AbstractContextManager[tuple[int, ...]]:
        return _binding(_components(os.fsencode(destination.parent)), frozenset())

    @contextmanager
    def open_installed() -> Iterator[DetachedStore]:
        if peer is None:
            with DetachedStore.open(destination, repository, read_only=True) as store:
                yield store
        else:
            with GovernedWorkflowReader.open(destination, repository) as reader:
                yield reader._metadata

    @contextmanager
    def initialize(path: Path) -> Iterator[DetachedStore]:
        if peer is None:
            with DetachedStore.initialize(path, repository) as store:
                yield store
        else:
            with GovernedWorkflowStore.initialize(path, repository) as store:
                store.receive_incremental(
                    peer.header,
                    peer.fetch,
                    root=peer.root,
                    record=peer.record,
                    epoch=peer.epoch,
                    policy=peer.policy,
                )
                yield store._metadata

    with bind() as chain:
        parent = chain[-1]
        leaf = os.fsencode(destination.name)
        try:
            os.stat(leaf, follow_symlinks=False, dir_fd=parent)
        except FileNotFoundError:
            pass
        else:
            with open_installed() as installed:
                verify(installed)
            _recheck_binding(chain, bind)
            os.fsync(parent)
            return

        temp = f".yeokcham-archive-{os.urandom(16).hex()}"
        os.mkdir(temp, 0o700, dir_fd=parent)
        _recheck_binding(chain, bind)
        with _fd(os.open(temp, linux.DIRECTORY, dir_fd=parent)) as stage:
            path = destination.parent / temp / "history"
            with initialize(path) as store:
                drafts: dict[SpaceState, list[_ArchivedDraft]] = {}
                for draft in history.drafts:
                    drafts.setdefault(draft.before, []).append(draft)
                for space in history.states:
                    store.register_workspace(space.workspace)
                for item in history.requests:
                    _install_drafts(store, drafts.pop(item.before, []))
                    if item.result is None:
                        with store._transaction("pending") as db:
                            store._insert_pending(
                                db, item.before, item.key, item.snapshot
                            )
                        continue
                    result = store.append_capture(
                        item.before.workspace,
                        item.snapshot,
                        objects.get,
                        expected=item.before,
                        key=item.key,
                    )
                    require(
                        result == item.result,
                        Code.INTEGRITY,
                        "installed Save receipt differs",
                    )
                for space in history.states:
                    _install_drafts(store, drafts.pop(space, []))
                require(
                    not drafts,
                    Code.INTEGRITY,
                    "archived draft preimage was not recovered",
                )
                verify(store)
                binding = os.fstat(store._files.root)
            _recheck_binding(chain, bind)
            actual = os.stat("history", follow_symlinks=False, dir_fd=stage)
            require(
                (actual.st_dev, actual.st_ino) == (binding.st_dev, binding.st_ino),
                Code.INTEGRITY,
                "verified archive stage was replaced",
            )
            linux._checked(
                linux._LIBC.renameat2(
                    stage, b"history", parent, leaf, _RENAME_NOREPLACE
                )
            )
            os.fsync(parent)
            os.fsync(stage)
        _recheck_binding(chain, bind)
        with open_installed() as installed:
            verify(installed)
        with suppress(OSError):
            os.rmdir(temp, dir_fd=parent)
            os.fsync(parent)
