from contextlib import closing

import pytest
import test_restore_prepared_store as prepared
from yeokcham import codec, content
from yeokcham.object_files import StoreError
from yeokcham.restore_apply_control import RestoreConfirmation
from yeokcham.restore_materialized_store import (
    RestoreMaterializedReader,
    RestoreMaterializedStore,
)
from yeokcham.restore_operation_progress import OperationPhase

REPO, SPACE, KEY, CHECKPOINT = (
    prepared.REPO,
    prepared.SPACE,
    prepared.KEY,
    prepared.CHECKPOINT,
)
probe = prepared.probe


@pytest.fixture
def operation(tmp_path):
    for store, path, work, original, expected, retained, _ in prepared.make_operation(
        tmp_path,
        RestoreMaterializedStore,
    ):
        staged = prepared.stage(store)
        prepared.prepare(store, staged)
        store.begin_applying(
            SPACE,
            key=KEY,
            expected_serial=1,
            confirmation=RestoreConfirmation(
                original.identity, staged.identity, staged.nonce
            ),
        )
        yield store, path, work, original, expected, retained, staged


def apply_all(store):
    return tuple(
        store.apply_next(SPACE, key=KEY, expected_serial=serial).pair
        for serial in range(2, 7)
    )


def materialize(store, serial=7):
    return store.materialize_restore(SPACE, key=KEY, expected_serial=serial)


def test_materialized_commits_exact_pairs_target_and_retained_snapshot(operation):
    store, path, work, original, expected, retained, staged = operation
    original_inode = (work / "convert" / "original-link").lstat().st_ino
    pairs = apply_all(store)
    result = materialize(store)
    assert result.operation.progress.phase is OperationPhase.MATERIALIZED
    assert result.operation.progress.serial == 8
    assert result.proof.state == retained.target
    assert tuple(pair.digest for pair in pairs) == result.proof.pair_digests
    assert (result.proof.first_serial, result.proof.last_serial) == (3, 7)
    wire = codec.decode(result.proof.wire)
    assert wire[:8] == [
        4,
        1,
        original.identity.raw,
        0,
        staged.identity.raw,
        3,
        7,
        retained.target.raw,
    ]
    assert wire[-1] == [pair.digest for pair in pairs]
    gen = prepared.generation(path, original)
    assert (gen / "0" / "original-link").lstat().st_ino == original_inode
    assert (gen / "2").read_bytes() == b"unsaved"
    assert (gen / "4" / "only-copy").read_bytes() == b"precious"
    assert store.workspace(SPACE).cursor == expected.cursor
    assert store.workspace(SPACE).version == expected.version
    with RestoreMaterializedReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) == result
        assert reader.verify_materialized(SPACE, KEY) == result
        assert reader.inspect_operation(SPACE, KEY) == result.operation
        kept = content.Verifier(reader._metadata._files.read).snapshot(
            result.proof.retained_state
        )
        assert kept[b"0", b"original-link"].data == b"../f"
        assert kept[b"4", b"only-copy"].data == b"precious"
        assert kept[b"2",].data == b"unsaved"
    with closing(prepared.plans.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute(
            "SELECT ordinal,digest FROM restore_materialized_pair ORDER BY ordinal"
        ).fetchall() == [(pair.ordinal, pair.digest) for pair in pairs]
    assert store.apply_next(SPACE, key=KEY, expected_serial=6).pair == pairs[-1]
    with pytest.raises(StoreError, match="RecoveryRequired"):
        store.apply_next(SPACE, key=KEY, expected_serial=8)

    (work / "later-work").write_bytes(b"later private change")
    assert materialize(store) == result
    with RestoreMaterializedReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) == result
        with pytest.raises(StoreError, match="target"):
            reader.verify_materialized(SPACE, KEY)
    assert (work / "later-work").read_bytes() == b"later private change"


def test_materialized_requires_every_acknowledgment(operation):
    store, path, _, _, _, _, _ = operation
    with pytest.raises(StoreError, match="every action"):
        materialize(store, 2)
    with RestoreMaterializedReader.open(path, REPO) as reader:
        assert (
            reader.inspect_operation(SPACE, KEY).progress.phase
            is OperationPhase.APPLYING
        )
        assert reader.inspect_materialized(SPACE, KEY) is None


@pytest.mark.parametrize(
    "change",
    [
        "extra-live",
        "edited-live",
        "foreign-live",
        "missing-slot",
        "edited-slot",
        "foreign-slot",
        "substituted-descendant",
        "extra-private",
    ],
)
def test_full_verification_refuses_later_changes(operation, change):
    store, path, work, original, expected, _, _ = operation
    apply_all(store)
    gen = prepared.generation(path, original)
    if change == "extra-live":
        (work / "later").write_bytes(b"unrelated live work")
    elif change == "edited-live":
        (work / "f").write_bytes(b"changed after acknowledgment")
    elif change == "foreign-live":
        installed = work / "f"
        installed.rename(path.parent / "saved-installed")
        installed.write_bytes(b"target executable")
        installed.chmod(0o700)
    elif change == "missing-slot":
        (gen / "2").rename(path.parent / "relocated-original")
    elif change == "edited-slot":
        (gen / "2").write_bytes(b"retained edit")
    elif change == "foreign-slot":
        (gen / "2").rename(path.parent / "saved-original")
        (gen / "2").write_bytes(b"unsaved")
    elif change == "substituted-descendant":
        old = gen / "0" / "original-link"
        old.rename(path.parent / "saved-link")
        old.symlink_to("../f")
    else:
        (gen / ".git").write_bytes(b"foreign slot must be visible")

    result = materialize(store)
    assert result.operation.progress.phase is OperationPhase.PAUSED
    assert result.operation.progress.reason == (
        "target-unverified" if change.endswith("-live") else "retention-unverified"
    )
    assert result.proof is None
    assert store.workspace(SPACE).cursor == expected.cursor
    assert (gen / "4" / "only-copy").read_bytes() == b"precious"
    assert materialize(store) == result
    with RestoreMaterializedReader.open(path, REPO) as reader:
        assert reader.inspect_materialized(SPACE, KEY) is None
        assert (
            reader.inspect_recovery(SPACE, KEY).blocker
            == result.operation.progress.reason
        )
