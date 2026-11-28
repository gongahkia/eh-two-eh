"""Resume a history directory by exact object identity after process death."""

import signal
import subprocess
import sys

import pytest
from ed25519_fixture import authority_epoch, external_signer
from test_public_projection import state
from test_reference_workflow import cli
from test_restore_executor_qualification import REPO
from yeokcham import content
from yeokcham.authority_bundle import verify_authority_bundle
from yeokcham.candidate_reference import BasisKind, VerifiedBasis
from yeokcham.errors import ContentError
from yeokcham.identities import RecordId, StoredObjectId
from yeokcham.reference_incremental_io import _write_header, write_incremental
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
from yeokcham.snapshot_packet import freeze_snapshot


def test_incremental_history_refuses_tampering_and_reuses_sealed_objects(tmp_path):
    root, member = (external_signer(tmp_path / name) for name in ("root", "member"))
    authority = authority_epoch(root, REPO, 0, None, [[member.public_key, 7]])
    epoch = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(authority,)
    ).heads[0]
    start, objects = state({b"file": (content.Mode.REGULAR, b"shared data")})
    basis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"g" * 32), start)
    bundle = tmp_path / "offer"
    with ReferenceWorkflowStore.initialize(tmp_path / "source", REPO) as source:
        source.set_authority(root.public_key, (authority,))
        source.seed(basis, freeze_snapshot(start, objects.get))
        write_incremental(bundle, source, basis.record, member)
        write_incremental(bundle, source, basis.record, member)
        extra = bundle / "objects" / "unrelated"
        extra.write_bytes(b"preserve")
        with pytest.raises(ContentError, match="unexpected objects"):
            write_incremental(bundle, source, basis.record, member)
        assert extra.read_bytes() == b"preserve"
        extra.unlink()
        # An existing v1 offer still replays with its original framing.
        (bundle / "controls").rmdir()
        embedded = source.offer_incremental(basis.record, member, lambda *_: None)
        legacy = _write_header(embedded, addressed=False)
        (bundle / "history").write_bytes(legacy)
        write_incremental(bundle, source, basis.record, member)
        assert (bundle / "history").read_bytes() == legacy
    recipient = tmp_path / "peer"
    cli(recipient, "init")
    pins = (root.public_key.hex(), basis.record.hex(), epoch.hex())
    args = (
        "workflow-receive",
        bundle,
        "--history",
        "--incremental",
        "--root",
        pins[0],
        "--record",
        pins[1],
        "--epoch",
        pins[2],
    )
    object_path = bundle / "objects" / start.hex()
    original = object_path.read_bytes()
    object_path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    assert cli(recipient, *args, rc=1)["code"] == "IntegrityFailure"
    object_path.write_bytes(original)
    child = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import os, signal, sys
from pathlib import Path
from yeokcham.authority_bundle import EpochId
from yeokcham.identities import RecordId, RepositoryId
from yeokcham.reference_incremental_io import open_incremental
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
path, repo, source, root, record, epoch = sys.argv[1:]
with ReferenceWorkflowStore.open(Path(path), RepositoryId.from_hex(repo)) as store:
    def interrupt(name):
        if name == 'workflow-history-object-retained':
            os.kill(os.getpid(), signal.SIGKILL)
    store._metadata.fault = interrupt
    with open_incremental(source) as (header, fetch):
        store.receive_incremental(header, fetch, root=bytes.fromhex(root),
                                  record=RecordId.from_hex(record), epoch=EpochId.from_hex(epoch))
""",
            str(recipient),
            REPO.hex(),
            str(bundle),
            *pins,
        ],
        capture_output=True,
        check=False,
        timeout=40,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    object_path.unlink()
    with ReferenceWorkflowStore.open(recipient, REPO) as peer:
        assert peer._metadata._files.read(StoredObjectId(start.raw)) == original
        with peer._metadata._connection() as db:
            assert db.execute("SELECT 1 FROM workflow_branch").fetchone() is None
    receipt = cli(recipient, *args)
    assert receipt["record"] == basis.record.hex() and cli(recipient, *args) == receipt
    assert cli(recipient, "space-list")["spaces"] == []
