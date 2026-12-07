"""Install verified private Saves and an optional governed checkpoint."""

import fcntl
import hashlib
import os
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, suppress
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory

from . import _observation_linux as linux
from . import archive_limits, archive_range, codec, governed_workflow_schema
from .archive_coverage import (
    ArchiveBase,
    ArchivedSave,
    ArchiveHistory,
    CiphertextId,
    SegmentedObjects,
    check_save_range,
    verify_archived_saves,
)
from .archive_image import archive_image
from .archive_portable import PortableHistory, install_portable_history, project_history
from .archive_receipt import ArchiveCompletion, recover_archive_objects
from .attachment_writer import _RENAME_NOREPLACE
from .authority_bundle import AuthorityBundle, EpochId
from .detached_store import DetachedStore, SpaceState
from .errors import Code, ContentError, require
from .governed_workflow_store import GovernedWorkflowReader, GovernedWorkflowStore
from .identities import (
    CaptureId,
    RecordId,
    RepositoryId,
    SnapshotId,
    StoredObjectId,
    WorkspaceId,
)
from .object_files import StoreError, check_runtime, checked_path, private_stat
from .observation import _binding, _components, _fd, _recheck_binding
from .private_store import CaptureResult, _arguments, _key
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
from .workflow_inbox import pending_revisions


@dataclass(frozen=True)
class ArchivedPeerHistory:
    header: HistoryHeader
    fetch: Resolver
    root: bytes
    record: RecordId
    epoch: EpochId
    policy: RecordId


@dataclass(frozen=True)
class ArchivedLayout:
    spaces: tuple[SpaceState, ...]
    shared_record: RecordId | None
    whole_history_limit: str | None
    pending_review: tuple[RecordId, ...] = ()
    save_range: archive_range.SaveRange | None = None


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


def _spaces(db: sqlite3.Connection) -> tuple[SpaceState, ...]:
    rows = db.execute(
        "SELECT id,version,cursor,next_seq FROM space ORDER BY id LIMIT 4097"
    ).fetchall()
    require(len(rows) <= 4096, Code.RESOURCE_LIMIT, "archive Space count")
    spaces = []
    for raw, version, cursor, next_seq in rows:
        space = WorkspaceId(raw)
        state = SpaceState(
            space,
            version,
            None if cursor is None else CaptureId(space, cursor),
            next_seq,
        )
        spaces.append(state)
    return tuple(spaces)


def _history(
    db: sqlite3.Connection,
    expected: ArchiveHistory,
    objects: set[StoredObjectId] | None = None,
) -> _History:
    spaces = []
    requests = []
    saves = []
    save_rows = []
    covered = {item.state for item in expected.saves}
    count = db.execute("SELECT count(*) FROM save_request").fetchone()[0]
    require(
        count <= archive_limits.SAVE_REQUESTS,
        Code.RESOURCE_LIMIT,
        "archive Save request count exceeds the whole-history recovery limit",
    )
    for archived in _spaces(db):
        space = archived.workspace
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
            (space.raw,),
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
                    snapshot in covered
                    or (
                        objects is not None and StoredObjectId(snapshot.raw) in objects
                    ),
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
                save_rows.append((space.raw, sequence, parent_seq, snapshot.raw, key))
                current = snapshot
                state = SpaceState(space, result, capture, sequence + 1)
        require(
            state == archived,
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


def _check_active_restore(db: sqlite3.Connection) -> None:
    require(
        db.execute("SELECT 1 FROM restore_active_owner LIMIT 1").fetchone() is None,
        Code.UNSUPPORTED,
        "archive has an active in-place restore",
    )


def archived_shared_record(db: sqlite3.Connection) -> RecordId | None:
    row = db.execute("SELECT current FROM workflow_branch WHERE singleton=1").fetchone()
    return None if row is None else RecordId(row[0])


def inspect_archive_layout(
    metadata: bytes,
    repo: RepositoryId,
    history: ArchiveHistory,
    objects: set[StoredObjectId],
    manifest: CiphertextId,
    *,
    inspect_review: bool = False,
    ranged: bool = False,
) -> ArchivedLayout:
    """Describe the authenticated image without verifying or installing object files."""
    if ranged:
        selection = check_save_range(metadata, repo, history)
        last = CaptureId(selection.space, selection.last)
        return ArchivedLayout(
            (SpaceState(selection.space, 0, last, None),),
            None,
            "this archive contains only its selected private Save range",
            save_range=selection,
        )
    with archive_image(metadata, repo) as (db, profile):
        verify_archived_saves(db, history)
        spaces = _spaces(db)
        shared = archived_shared_record(db)
        limitation = None
        try:
            _check_active_restore(db)
            require(
                shared is None or profile == governed_workflow_schema.PROFILE,
                Code.UNSUPPORTED,
                "shared history is in an older archive profile",
            )
            _installation_history(db, profile, history, objects, manifest)
        except ContentError as error:
            if error.code not in (Code.UNSUPPORTED, Code.RESOURCE_LIMIT):
                raise
            limitation = str(error)
        pending = (
            tuple(RecordId(raw) for raw in islice(pending_revisions(db), 21))
            if inspect_review
            and shared is not None
            and profile == governed_workflow_schema.PROFILE
            else ()
        )
        return ArchivedLayout(spaces, shared, limitation, pending)


def _installation_history(
    db: sqlite3.Connection,
    profile: str,
    history: ArchiveHistory,
    objects: set[StoredObjectId] | None,
    manifest: CiphertextId | None,
) -> _History | PortableHistory:
    try:
        return _history(db, history, objects)
    except ContentError as error:
        if (
            error.code != Code.UNSUPPORTED
            or profile != governed_workflow_schema.PROFILE
            or manifest is None
            or objects is None
        ):
            raise
    return project_history(db, history, manifest, objects)


def _read_image(
    raw: bytes,
    repo: RepositoryId,
    expected: ArchiveHistory,
    peer: ArchivedPeerHistory | None = None,
    objects: set[StoredObjectId] | None = None,
    *,
    require_peers: bool = False,
    manifest: CiphertextId | None = None,
    segmented: bool = False,
) -> _History | PortableHistory:
    with archive_image(raw, repo) as (db, profile):
        _check_active_restore(db)
        if peer is not None:
            require(
                profile == governed_workflow_schema.PROFILE,
                Code.UNSUPPORTED,
                "governed recovery requires a governed archive image",
            )
            _verify_peer(db, repo, peer)
        elif require_peers:
            require(
                archived_shared_record(db) is None,
                Code.UNAVAILABLE,
                "shared archive requires its independently pinned peer checkpoint. "
                "Use backup inventory to inspect this archive and list exact Saves.",
            )
        if segmented and profile == governed_workflow_schema.PROFILE:
            assert manifest is not None and objects is not None
            return project_history(db, expected, manifest, objects)
        return _installation_history(db, profile, expected, objects, manifest)


def _stage_name(
    leaf: bytes,
    completion: ArchiveCompletion,
    receipt_key: bytes,
    managed: bool,
    peer: ArchivedPeerHistory | None,
) -> str:
    pins: codec.Value = (
        None
        if peer is None
        else [peer.root, peer.record.raw, peer.epoch.raw, peer.policy.raw]
    )
    encoded = codec.encode(
        [1, leaf, completion.signing_bytes(), receipt_key, managed, pins]
    )
    return ".yeokcham-archive-resume-" + hashlib.sha256(encoded).hexdigest()


def _resume_request(store: DetachedStore, item: _SaveRequest) -> bool:
    """Match a durable receipt before skipping any work in a resumed stage."""
    with store._connection() as db:
        found = store._request(db, item.before.workspace, item.key)
    if found is None:
        return False
    require(
        (found.snapshot, found.expected_version, found.parent)
        == (item.snapshot, item.before.version, item.before.cursor)
        and (found.result is None or found.result == item.result),
        Code.INTEGRITY,
        "staged Save request differs from the archive",
    )
    # A pending receipt for a completed archived Save must still finish the write.
    return found.result == item.result


def _install_requests(
    store: DetachedStore,
    history: _History,
    objects: Mapping[StoredObjectId, bytes],
    *,
    resume: bool,
    progress: Callable[[str], None] | None,
) -> None:
    drafts: dict[SpaceState, list[_ArchivedDraft]] = {}
    for draft in history.drafts:
        drafts.setdefault(draft.before, []).append(draft)
    for space in history.states:
        store.register_workspace(space.workspace)
    total = len(history.requests)
    reused = 0
    for index, item in enumerate(history.requests, 1):
        _install_drafts(store, drafts.pop(item.before, []))
        _key(item.key)
        with store._writer(item.before.workspace):
            if resume and _resume_request(store, item):
                reused += 1
            elif item.result is None:
                store._publish(item.snapshot, objects.get, reuse_existing=True)
                with store._transaction("pending") as db:
                    require(
                        store._state(db, item.before.workspace) == item.before,
                        Code.INTEGRITY,
                        "staged pending Save preimage differs from the archive",
                    )
                    store._insert_pending(db, item.before, item.key, item.snapshot)
            else:
                result = store._append_capture_locked(
                    item.before.workspace,
                    item.snapshot,
                    objects.get,
                    expected=item.before,
                    key=item.key,
                    reuse_existing=True,
                )
                require(
                    result == item.result,
                    Code.INTEGRITY,
                    "installed Save receipt differs",
                )
        if progress is not None and (index == 1 or index % 25 == 0 or index == total):
            progress(f"Processed {index}/{total} Save requests ({reused} reused).")
    for space in history.states:
        _install_drafts(store, drafts.pop(space, []))
    require(not drafts, Code.INTEGRITY, "archived draft preimage was not recovered")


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
    base: ArchiveBase | None = None,
    peer: ArchivedPeerHistory | None = None,
    managed: bool = False,
    progress: Callable[[str], None] | None = None,
) -> tuple[SpaceState, ...]:
    """Recover private Saves, optionally alongside the same governed checkpoint."""
    destination = checked_path(destination)
    check_runtime(destination)
    repository = expected_completion.scope.repository
    if progress is not None:
        progress("Verifying the encrypted archive and its history.")
    _, objects, image = recover_archive_objects(
        expected_completion=expected_completion,
        trusted_receipt_key=trusted_receipt_key,
        signature=signature,
        recovery_key=recovery_key,
        wrapped_key=wrapped_key,
        expected=expected,
        encrypted_manifest=encrypted_manifest,
        read=read,
        base=base,
    )
    inventory = set(objects)
    segmented = managed and isinstance(objects, SegmentedObjects)
    history = _read_image(
        image,
        repository,
        expected,
        peer,
        inventory,
        require_peers=managed,
        manifest=expected_completion.manifest if managed else None,
        segmented=segmented,
    )
    states = (
        history.cursors() if isinstance(history, PortableHistory) else history.states
    )

    def projection(db: sqlite3.Connection) -> _History | PortableHistory:
        # Older releases replayed small linear archives into an ordinary
        # Store. Keep accepting that exact installed or interrupted projection.
        if (
            segmented
            and isinstance(history, PortableHistory)
            and len(expected.saves) <= archive_limits.LEGACY_SAVES
            and db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='archive_install'"
            ).fetchone()
            is None
        ):
            with archive_image(image, repository) as (archived_db, _):
                return _history(archived_db, expected, inventory)
        return history

    def verify(store: DetachedStore) -> None:
        with store._reader():
            verified = None
            with store._connection() as db:
                installed = projection(db)
                if isinstance(installed, PortableHistory):
                    portable = db.execute(
                        "SELECT 1 FROM sqlite_schema WHERE name='archive_install'"
                    ).fetchone()
                    require(
                        portable is not None,
                        Code.INTEGRITY,
                        "existing Store was not installed from this archive",
                    )
                    require(
                        db.execute("SELECT manifest FROM archive_install").fetchall()
                        == [(installed.manifest.raw,)]
                        and project_history(db, expected, installed.manifest, inventory)
                        == installed,
                        Code.INTEGRITY,
                        "installed portable history differs",
                    )
                    for _, space, key, *_ in installed.drafts:
                        store._draft(db, WorkspaceId(space), key)
                    roots = installed.roots()
                else:
                    require(
                        _history(db, expected, inventory) == installed,
                        Code.INTEGRITY,
                        "installed archive history differs",
                    )
                    for draft in installed.drafts:
                        store._draft(db, draft.before.workspace, draft.key)
                    roots = {item.snapshot for item in installed.requests}
                if peer is not None:
                    verified = _verify_peer(db, repository, peer)
            if verified is not None:
                graph, trust = verified
                verify_incremental_content(graph, store._files.read, lambda *_: None)
                graph.verify_records(trust, store._files.read, incremental=True)
            if segmented and isinstance(installed, PortableHistory):
                # This recovery already verified the full archived closure and
                # the projection pins. Check each installed frame by its exact
                # content address instead of re-chunking every retained Save.
                for identity in objects:
                    require(
                        store._files.read(identity) is not None,
                        Code.INTEGRITY,
                        f"missing installed archive object {identity.hex()}",
                    )
            else:
                for root in roots:
                    store._verify(root)
            store._files.check_binding()

    def bind() -> AbstractContextManager[tuple[int, ...]]:
        return _binding(_components(os.fsencode(destination.parent)), frozenset())

    @contextmanager
    def open_installed() -> Iterator[DetachedStore]:
        if peer is None and not managed:
            with DetachedStore.open(destination, repository, read_only=True) as store:
                yield store
        else:
            with GovernedWorkflowReader.open(destination, repository) as reader:
                yield reader._metadata

    @contextmanager
    def open_stage(path: Path) -> Iterator[DetachedStore]:
        if peer is None and not managed:
            with DetachedStore.open(path, repository) as store:
                yield store
        else:
            with GovernedWorkflowStore.open(path, repository) as store:
                if peer is not None:
                    store.receive_incremental(
                        peer.header,
                        peer.fetch,
                        root=peer.root,
                        record=peer.record,
                        epoch=peer.epoch,
                        policy=peer.policy,
                    )
                yield store._metadata

    def verify_installed(chain: tuple[int, ...]) -> None:
        if progress is not None:
            progress("Verifying the installed history.")
        with open_installed() as installed:
            verify(installed)
        _recheck_binding(chain, bind)
        os.fsync(chain[-1])

    with bind() as chain:
        parent = chain[-1]
        leaf = os.fsencode(destination.name)
        try:
            os.stat(leaf, follow_symlinks=False, dir_fd=parent)
        except FileNotFoundError:
            pass
        else:
            verify_installed(chain)
            return states

        temp = _stage_name(
            leaf, expected_completion, trusted_receipt_key, managed, peer
        )
        with suppress(FileExistsError):
            os.mkdir(temp, 0o700, dir_fd=parent)
            os.fsync(parent)
        _recheck_binding(chain, bind)
        with _fd(os.open(temp, linux.DIRECTORY, dir_fd=parent)) as stage:
            private_stat(stage, directory=True)
            try:
                fcntl.flock(stage, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise StoreError(
                    "Busy", "archive recovery is already running for these pins"
                ) from error
            require(
                os.path.samestat(
                    os.fstat(stage), os.stat(temp, dir_fd=parent, follow_symlinks=False)
                ),
                Code.INTEGRITY,
                "archive staging directory was replaced",
            )
            path = destination.parent / temp / "history"
            try:
                os.stat("history", dir_fd=stage, follow_symlinks=False)
            except FileNotFoundError:
                resume = False
                # A power cut during initialization must never leave an admitted stage.
                with TemporaryDirectory(prefix=".init-", dir=path.parent) as scratch:
                    empty = Path(scratch) / "history"
                    initialize: Callable[
                        [Path, RepositoryId], AbstractContextManager[object]
                    ]
                    if isinstance(history, PortableHistory):
                        initialize = GovernedWorkflowStore.initialize_archive_stage
                    elif peer is None and not managed:
                        initialize = DetachedStore.initialize
                    else:
                        initialize = GovernedWorkflowStore.initialize
                    with initialize(empty, repository):
                        pass
                    with _fd(os.open(scratch, linux.DIRECTORY)) as source:
                        linux._checked(
                            linux._LIBC.renameat2(
                                source, b"history", stage, b"history", _RENAME_NOREPLACE
                            )
                        )
                    os.fsync(stage)
            else:
                resume = True
            if progress is not None:
                progress(
                    "Resuming staged history."
                    if resume
                    else "Installing private history."
                )
            with open_stage(path) as store:
                with store._connection() as db:
                    target_history = projection(db)
                if isinstance(target_history, PortableHistory):
                    install_portable_history(store, target_history, objects, progress)
                else:
                    _install_requests(
                        store, target_history, objects, resume=resume, progress=progress
                    )
                if progress is not None:
                    progress("Verifying staged history before making it available.")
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
            verify_installed(chain)
            with suppress(OSError):
                os.rmdir(temp, dir_fd=parent)
                os.fsync(parent)
    return states
