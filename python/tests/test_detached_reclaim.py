"""Exercise exact reclamation, recovery and retained-root fencing."""

import errno

import pytest
from test_public_projection import state
from test_restore_executor_qualification import REPO, SPACE, attached, stage
from yeokcham import content
from yeokcham.detached_reclaim import plan_reclamation, reclaim_objects
from yeokcham.detached_store import DetachedStore
from yeokcham.errors import ContentError
from yeokcham.identities import StoredObjectId
from yeokcham.managed_rebind import ReboundRestoreStore
from yeokcham.object_files import StoreError


def test_detached_quarantine_reopens_and_repairs_objects_needed_again(tmp_path):
    path = tmp_path / "store"
    initial, initial_frames = state({b"tracked": (content.Mode.REGULAR, b"prior")})
    later, later_frames = state({b"tracked": (content.Mode.REGULAR, b"later")})
    additional, frames = state({b"orphan": (content.Mode.REGULAR, b"never saved")})
    purge = StoredObjectId(additional.raw)
    with DetachedStore.initialize(path, REPO) as store:
        empty = store.register_workspace(SPACE)
        first = store.append_capture(
            SPACE, initial, initial_frames.get, expected=empty, key=b"initial"
        )
        with store._writer(SPACE):
            store._publish(later, later_frames.get)
            store._publish(additional, frames.get)
        private = path / "objects" / "unexpected"
        private.write_bytes(b"foreign")
        plan = plan_reclamation(store)
        assert (
            set(plan.unreachable)
            == (later_frames.keys() | frames.keys()) - initial_frames.keys()
        )
        assert plan.quarantined == ()
        with store._reader(), pytest.raises(StoreError, match="Busy"):
            reclaim_objects(store, plan.unreachable)
        assert plan_reclamation(store) == plan

        def cut(event):
            if event == "reclamation-quarantined":
                raise OSError(errno.EIO, "interrupted quarantine")

        store.fault = cut
        with pytest.raises(StoreError, match="interrupted quarantine"):
            reclaim_objects(store, plan.unreachable)

    with DetachedStore.open(path, REPO) as store:
        assert len(plan_reclamation(store).quarantined) == 1
        reclaim_objects(store, plan.unreachable)
        assert plan_reclamation(store).quarantined == plan.unreachable
        assert (
            store.read_snapshot(first.capture, max_file_bytes=64)[(b"tracked",)].data
            == b"prior"
        )
        second = store.append_capture(
            SPACE, later, lambda _: None, expected=store.workspace(SPACE), key=b"later"
        )
        assert (
            store.read_snapshot(second.capture, max_file_bytes=64)[(b"tracked",)].data
            == b"later"
        )
        with pytest.raises(ContentError, match="now retained"):
            reclaim_objects(store, (StoredObjectId(later.raw),), purge=True)
        assert reclaim_objects(store, (purge,), purge=True) == (purge,)
        assert reclaim_objects(store, (purge,), purge=True) == ()
        assert private.read_bytes() == b"foreign"


def test_unverified_pending_closure_fences_reclamation(tmp_path):
    target, _ = state({b"pending": (content.Mode.REGULAR, b"missing object graph")})
    with DetachedStore.initialize(tmp_path / "store", REPO) as store:
        empty = store.register_workspace(SPACE)

        def cut(event):
            if event == "pending-committed":
                raise RuntimeError("committed pending")

        store.fault = cut
        with pytest.raises(RuntimeError, match="committed pending"):
            store.append_capture(
                SPACE, target, lambda _: None, expected=empty, key=b"pending"
            )
        with pytest.raises(ContentError, match="missing object"):
            plan_reclamation(store)


def test_managed_gc_keeps_operation_state_and_evidence_while_purging_orphans(tmp_path):
    with attached(tmp_path, store_type=ReboundRestoreStore) as (
        store,
        path,
        work,
        attachment,
    ):
        member = work / "work"
        member.write_bytes(b"target bytes")
        target = store.save_attached(SPACE, b"target")
        member.write_bytes(b"working bytes")
        store.save_attached(SPACE, b"current")
        member.write_bytes(b"unsaved bytes")
        restore = stage(store, path, work, attachment, target)
        restore.prepare()
        serial = restore.apply_all()
        (raw,) = restore.rows("SELECT observation FROM restore_applied_pair")[0]
        proof = StoredObjectId(raw)
        meta = store._metadata
        orphan, frames = state(
            {b"orphan": (content.Mode.REGULAR, b"outside retained scope")}
        )
        with meta._writer(SPACE):
            meta._publish(orphan, frames.get)
        plan = plan_reclamation(meta)
        assert set(plan.unreachable) == frames.keys()
        evidence = path / "objects" / proof.hex()
        off = path / "objects" / "fixture-proof"
        evidence.rename(off)
        with pytest.raises(ContentError, match="missing object"):
            reclaim_objects(meta, plan.unreachable)
        off.rename(evidence)
        assert reclaim_objects(meta, plan.unreachable) == plan.unreachable
        assert reclaim_objects(meta, plan.unreachable, purge=True) == plan.unreachable
        assert (restore.slots / "0").read_bytes() == b"unsaved bytes"
        restore.materialize(serial)
        restore.commit(serial + 1)
        assert restore.complete(serial + 2).receipt is not None
        assert plan_reclamation(meta).unreachable == ()
