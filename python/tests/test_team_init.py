"""Check atomic bootstrap at both sides of a process death and on an existing store."""

import multiprocessing
import os
import signal

import pytest
from ed25519_fixture import authority_epoch, external_signer
from yeokcham.authority_bundle import Permission
from yeokcham.errors import ContentError
from yeokcham.governed_workflow_store import GovernedWorkflowStore
from yeokcham.identities import RepositoryId
from yeokcham.object_files import StoreError
from yeokcham.reference_history_db import genesis

REPO = RepositoryId(b"t" * 32)


@pytest.mark.parametrize("phase", ["before-commit", "committed"])
def test_initialize_team_after_interruption(tmp_path, phase):
    path = tmp_path / "db"
    signer = external_signer(tmp_path / "root")
    publisher, reviewer = b"p" * 32, b"r" * 32
    with GovernedWorkflowStore.initialize(path, REPO):
        pass

    def interrupted():
        def stop(event):
            if event == "team-init-" + phase:
                os.kill(os.getpid(), signal.SIGKILL)

        with GovernedWorkflowStore.open(path, REPO) as writer:
            writer._metadata.fault = stop
            writer.initialize_team(publisher, reviewer, signer)

    child = multiprocessing.get_context("fork").Process(target=interrupted)
    child.start()
    child.join(30)
    if child.is_alive():
        child.kill()
        child.join()
        pytest.fail("interrupted initializer timed out")
    assert child.exitcode == -signal.SIGKILL
    with GovernedWorkflowStore.open(path, REPO) as writer:
        with writer._metadata._connection(read_only=False) as db:
            counts = tuple(
                db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                for table in (
                    "workflow_authority",
                    "workflow_branch",
                    "workflow_basis",
                    "workflow_policy",
                    "workflow_head",
                )
            )
            assert counts == (int(phase == "committed"),) * 5
        basis, policy = writer.initialize_team(publisher, reviewer, signer)
        assert writer.accepted() == basis and policy.approvals == 1
        assert writer._trust().bundle.trusted_root == signer.public_key


def test_team_init_preserves_manually_pinned_authority(tmp_path):
    signer = external_signer(tmp_path / "root")
    wire = authority_epoch(signer, REPO, 0, None, [[signer.public_key, 7]])
    with GovernedWorkflowStore.initialize(tmp_path / "db", REPO) as writer:
        writer.set_authority(signer.public_key, (wire,))
        with pytest.raises(StoreError, match="existing team setup differs"):
            writer.initialize_team(b"p" * 32, b"r" * 32, signer)
        assert writer._trust().records == (wire,)
        with writer._metadata._connection() as db:
            assert genesis(db, REPO) is None
            assert not db.execute("SELECT 1 FROM workflow_policy").fetchall()


def test_two_initializers_cannot_replace_each_others_team(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    signer = external_signer(tmp_path / "root")
    path = tmp_path / "db"
    with GovernedWorkflowStore.initialize(path, REPO):
        pass
    start = Barrier(2, timeout=10)

    def initialize(publisher):
        with GovernedWorkflowStore.open(path, REPO, timeout=5) as writer:
            start.wait()
            try:
                return writer.initialize_team(publisher, signer.public_key, signer)
            except StoreError as exc:
                assert exc.code == "RequestMismatch"
                return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(initialize, (b"a" * 32, b"b" * 32)))
    assert results.count(None) == 1
    basis, policy = next(result for result in results if result is not None)
    with GovernedWorkflowStore.open(path, REPO) as writer:
        assert writer.accepted() == basis
        with writer._metadata._connection() as db:
            assert writer._policy(db, writer._authority(db)) == policy


def test_accepting_reviewer_replacement_keeps_exact_historical_grants(tmp_path):
    root = external_signer(tmp_path / "root")
    publisher, old, other, new = (byte * 32 for byte in (b"p", b"o", b"r", b"n"))
    with GovernedWorkflowStore.initialize(tmp_path / "db", REPO) as store:
        basis, initial = store.initialize_team(publisher, (old, other), root)
        with pytest.raises(ContentError, match="outside the current team roster"):
            store.replace_reviewer(old, other, root)
        replaced, changed = store.replace_reviewer(old, new, root)
        assert changed and replaced.parent == initial.identity
        assert store.replace_reviewer(old, new, root) == (replaced, False)
        with pytest.raises(ContentError, match="not a current accepting reviewer"):
            store.replace_reviewer(b"f" * 32, new, root)
        bundle = store._trust().bundle
        assert (
            bundle.historical_key(initial.roster.epoch, old, Permission.ACCEPT) == old
        )
        assert (
            bundle.admission_key(replaced.roster.epoch, new, Permission.BRANCH) == new
        )
        assert (
            bundle.admission_key(replaced.roster.epoch, other, Permission.ACCEPT)
            == other
        )
        with pytest.raises(ContentError, match="no exact authority grant"):
            bundle.admission_key(replaced.roster.epoch, old, Permission.ACCEPT)
        assert store.accepted() == basis


@pytest.mark.parametrize("phase", ["before-commit", "committed"])
def test_publisher_revocation_is_atomic_and_replayable(tmp_path, phase):
    path = tmp_path / "db"
    root = external_signer(tmp_path / "root")
    revoked, retained, reviewer = b"a" * 32, b"b" * 32, b"r" * 32
    with GovernedWorkflowStore.initialize(path, REPO) as writer:
        with pytest.raises(ContentError, match="distinct Ed25519 keys"):
            writer.initialize_team((revoked, revoked), reviewer, root)
        with pytest.raises(ContentError, match="distinct Ed25519 keys"):
            writer.initialize_team((revoked, reviewer), reviewer, root)
        basis, initial = writer.initialize_team((revoked, retained), reviewer, root)
        assert writer.initialize_team((retained, revoked), reviewer, root) == (
            basis,
            initial,
        )
        with pytest.raises(ContentError, match="publisher-only"):
            writer.change_publisher(reviewer, root, add=False)
        with pytest.raises(ContentError, match="pinned authority signer"):
            writer.change_publisher(
                revoked, external_signer(tmp_path / "other"), add=False
            )

    def interrupted():
        def stop(event):
            if event == "team-membership-" + phase:
                os.kill(os.getpid(), signal.SIGKILL)

        with GovernedWorkflowStore.open(path, REPO) as writer:
            writer._metadata.fault = stop
            writer.change_publisher(revoked, root, add=False)

    child = multiprocessing.get_context("fork").Process(target=interrupted)
    child.start()
    child.join(30)
    if child.is_alive():
        child.kill()
        child.join()
        pytest.fail("interrupted membership change timed out")
    assert child.exitcode == -signal.SIGKILL

    with GovernedWorkflowStore.open(path, REPO) as writer:
        committed = phase == "committed"
        with writer._metadata._connection() as db:
            trust = writer._authority(db)
            assert trust.generation == int(committed)
            visible = writer._policy(db, trust)
            assert (revoked in dict(visible.roster.devices)) != committed
        updated, changed = writer.change_publisher(revoked, root, add=False)
        trust = writer._trust().bundle
        assert changed != committed
        assert updated.parent == initial.identity
        assert updated.roster.epoch == trust.heads[0]
        assert revoked not in dict(updated.roster.devices)
        assert writer.change_publisher(revoked, root, add=False) == (updated, False)
        assert writer.initialize_team((retained, revoked), reviewer, root) == (
            basis,
            initial,
        )
        with pytest.raises(ContentError, match="no exact authority grant"):
            trust.admission_key(updated.roster.epoch, revoked, Permission.PUBLISH)
        assert (
            trust.historical_key(initial.roster.epoch, revoked, Permission.PUBLISH)
            == revoked
        )
        assert (
            trust.admission_key(updated.roster.epoch, retained, Permission.PUBLISH)
            == retained
        )
        restored, changed = writer.change_publisher(revoked, root, add=True)
        assert changed and restored.parent == updated.identity
        assert writer.change_publisher(revoked, root, add=True) == (restored, False)
        assert restored.roster.devices == initial.roster.devices
        assert writer.accepted() == basis
