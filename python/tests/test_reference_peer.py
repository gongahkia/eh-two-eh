"""Exercise pinned bootstrap and bounded HTTPS receipt on disposable peers."""

import functools
import hashlib
import http.server
import signal
import ssl
import subprocess
import sys
import threading
from collections import Counter
from contextlib import closing

import pytest
from ed25519_fixture import authority_epoch, external_signer
from test_public_projection import state
from test_reference_workflow import cli
from test_restore_executor_qualification import REPO, SPACE, attached
from yeokcham import content, reference_https
from yeokcham.acceptance_reference import AcceptanceIntent, SignedAcceptance
from yeokcham.authority_bundle import verify_authority_bundle
from yeokcham.candidate_reference import BasisKind, TopicId, VerifiedBasis
from yeokcham.errors import Code, ContentError
from yeokcham.identities import RecordId, StoredObjectId
from yeokcham.public_projection import Selection
from yeokcham.reference_history_io import write_history
from yeokcham.reference_incremental_io import (
    _write_header,
    open_incremental,
    write_incremental,
)
from yeokcham.reference_offer_io import (
    read_bootstrap,
    read_bootstrap_stream,
    write_bootstrap,
    write_offer,
)
from yeokcham.reference_reconcile import ReconcileIntent, SignedReconciliation
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
from yeokcham.snapshot_packet import freeze_snapshot


def _https_context(tmp_path):
    cert, key = tmp_path / "fixture.crt", tmp_path / "fixture.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            key,
            "-out",
            cert,
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        capture_output=True,
        check=True,
        timeout=20,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    return context, cert


def test_two_pinned_peers_bootstrap_and_receive_exact_public_bytes(
    tmp_path, monkeypatch
):
    root = external_signer(tmp_path / "root.pem")
    member = external_signer(tmp_path / "member.pem")
    signed_epoch = authority_epoch(root, REPO, 0, None, [[member.public_key, 7]])
    epoch = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(signed_epoch,)
    ).heads[0]
    initial, bodies = state({b"readme": (content.Mode.REGULAR, b"agreed basis")})
    genesis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"g" * 32), initial)
    remote = tmp_path / "endpoint"
    remote.mkdir()
    with attached(tmp_path / "source", store_type=ReferenceWorkflowStore) as (
        source,
        _,
        work,
        _,
    ):
        source.set_authority(root.public_key, (signed_epoch,))
        source.seed(genesis, freeze_snapshot(initial, bodies.get))
        (work / "shared").write_bytes(b"deliberately offered")
        (work / "private").write_bytes(b"private scratch")
        saved = source.save_attached(SPACE, b"source")
        source.reserve(
            saved.capture,
            b"public",
            topic=TopicId(b"t" * 16),
            previous=None,
            basis=genesis,
            selections=(Selection((b"shared",)),),
            epoch=epoch,
            author=member.public_key,
        )
        candidate = source.publish(SPACE, b"public", member)
        boot = source.offer_bootstrap(genesis.record, member)
        write_bootstrap(remote / "bootstrap", boot)
        write_bootstrap(remote / "bootstrap", boot)
        assert read_bootstrap(remote / "bootstrap") == boot
        offer = source.offer(candidate.identity)
        assert all(b"private scratch" not in raw for _, raw in offer.packet.objects)
        assert all(b"private scratch" not in raw for _, raw in boot.packet.objects)
        write_offer(remote / "candidate", offer)
        write_offer(
            remote / "compact-candidate", source.offer(candidate.identity, compact=True)
        )
        intent = AcceptanceIntent(
            genesis,
            candidate.identity,
            candidate.intent.state,
            epoch,
            member.public_key,
        )
        accepted = source.accept(
            b"accepted",
            SignedAcceptance(intent, member.sign_exact(intent.signing_bytes())),
        )
        history = source.offer_history(accepted.record, member)
        assert all(b"private scratch" not in raw for _, raw in history.packet.objects)
        write_history(remote / "history", history)
        write_incremental(remote / "incremental", source, accepted.record, member)
        inline_header = _write_header(
            source.offer_incremental(accepted.record, member, lambda *_: None),
            addressed=False,
        )

    context, cert = _https_context(tmp_path)
    stalled = threading.Event()
    release = threading.Event()
    object_requests = []
    control_requests = []
    incremental_connections = []
    probe_connections = []

    class Handler(http.server.SimpleHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            if self.path == "/incremental/history" or self.path.startswith(
                "/incremental/controls/"
            ):
                incremental_connections.append(self.client_address)
            if self.path.startswith("/incremental/objects/"):
                object_requests.append(self.path)
            if self.path.startswith("/incremental/controls/"):
                control_requests.append(self.path)
            if self.path == "/stalled":
                stalled.set()
                release.wait(timeout=5)
                return
            if self.path == "/interrupted":
                self.send_response(200)
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b"partial")
                self.close_connection = True
                return
            if self.path in ("/probe", "/stale", "/connection-close"):
                probe_connections.append(self.client_address)
                self.send_response(200)
                self.send_header("Content-Length", "5")
                if self.path == "/connection-close":
                    self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b"probe")
                if self.path == "/stale":
                    self.close_connection = True
                return
            super().do_GET()

    handler = functools.partial(Handler, directory=str(remote))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        daemon = threading.Thread(target=server.serve_forever, daemon=True)
        daemon.start()
        try:
            recipient = tmp_path / "recipient"
            cli(recipient, "init")
            origin = f"https://127.0.0.1:{server.server_port}"
            with monkeypatch.context() as short_deadline:
                short_deadline.setattr(reference_https, "_TRANSFER_TIMEOUT", 0.5)
                with pytest.raises(
                    ContentError, match="HTTPS artifact transfer unavailable"
                ):
                    reference_https.fetch_artifact(
                        origin + "/stalled", read_bootstrap_stream, ca_file=cert
                    )
                assert stalled.is_set() and not release.is_set()
                release.set()
            with pytest.raises(ContentError, match="Retry with the same URL") as cut:
                reference_https.fetch_artifact(
                    origin + "/interrupted", read_bootstrap_stream, ca_file=cert
                )
            assert cut.value.code is Code.UNAVAILABLE
            with closing(
                reference_https.HTTPSArtifacts(origin, ca_file=cert)
            ) as artifacts:
                for suffix in (
                    "/probe",
                    "/stale",
                    "/connection-close",
                    "/probe",
                ):
                    assert (
                        artifacts.fetch(lambda stream: stream.read(), suffix=suffix)
                        == b"probe"
                    )
            first, stale, explicit_close, last = probe_connections
            assert first == stale
            assert len({first, explicit_close, last}) == 3
            pinned = ("--epoch", epoch.hex(), "--record", genesis.record.hex())
            acquire = ("workflow-receive", origin + "/bootstrap", *pinned)
            assert (
                cli(recipient, *acquire, "--root", root.public_key.hex(), rc=1)["code"]
                == "Unavailable"
            )
            assert (
                cli(
                    recipient,
                    *acquire,
                    "--ca-file",
                    cert,
                    "--root",
                    member.public_key.hex(),
                    rc=1,
                )["code"]
                == "IntegrityFailure"
            )

            worker = """
import os, signal, sys
from pathlib import Path
from yeokcham.authority_bundle import EpochId
from yeokcham.identities import RecordId, RepositoryId
from yeokcham.reference_offer_io import read_bootstrap
from yeokcham.reference_workflow_store import ReferenceWorkflowStore
path, artifact, repo, root, record, epoch, cut = sys.argv[1:]
def interrupt(event):
    if event == cut:
        os.kill(os.getpid(), signal.SIGKILL)
with ReferenceWorkflowStore.open(Path(path), RepositoryId.from_hex(repo)) as store:
    store._metadata.fault = interrupt
    store.receive_bootstrap(read_bootstrap(Path(artifact)), root=bytes.fromhex(root),
                            record=RecordId.from_hex(record), epoch=EpochId.from_hex(epoch))
"""
            for cut, installed in (
                ("workflow-bootstrap-before-commit", False),
                ("workflow-bootstrap-committed", True),
            ):
                killed = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        "-c",
                        worker,
                        str(recipient),
                        str(remote / "bootstrap"),
                        REPO.hex(),
                        root.public_key.hex(),
                        genesis.record.hex(),
                        epoch.hex(),
                        cut,
                    ],
                    capture_output=True,
                    check=False,
                    timeout=30,
                )
                assert killed.returncode == -signal.SIGKILL, killed.stderr
                with (
                    ReferenceWorkflowStore.open(recipient, REPO) as reopened,
                    reopened._metadata._connection(read_only=False) as db,
                ):
                    for table in ("workflow_branch", "workflow_authority"):
                        assert db.execute(
                            f"SELECT count(*) FROM {table}"
                        ).fetchone() == (int(installed),)
            assert (
                cli(
                    recipient,
                    *acquire,
                    "--ca-file",
                    cert,
                    "--root",
                    root.public_key.hex(),
                )["state"]
                == initial.hex()
            )
            receive = (
                "workflow-receive",
                origin + "/candidate",
                "--ca-file",
                cert,
                "--record",
            )
            assert (
                cli(recipient, *receive, genesis.record.hex(), rc=1)["code"]
                == "IntegrityFailure"
            )
            assert (
                cli(recipient, *receive, candidate.identity.hex())["record"]
                == candidate.identity.hex()
            )
            assert (
                cli(
                    recipient,
                    "workflow-receive",
                    origin + "/compact-candidate",
                    "--ca-file",
                    cert,
                    "--record",
                    candidate.identity.hex(),
                )["record"]
                == candidate.identity.hex()
            )
            assert (
                cli(recipient, *receive, candidate.identity.hex())["record"]
                == candidate.identity.hex()
            )
            assert cli(recipient, "workflow-status")["record"] == genesis.record.hex()
            assert cli(recipient, "space-list")["spaces"] == []
            clone = tmp_path / "established-clone"
            cli(clone, "init")
            clone_args = (
                "workflow-receive",
                origin + "/history",
                "--history",
                "--ca-file",
                cert,
                "--root",
                root.public_key.hex(),
                "--epoch",
                epoch.hex(),
                "--record",
            )
            assert (
                cli(clone, *clone_args, genesis.record.hex(), rc=1)["code"]
                == "IntegrityFailure"
            )
            assert (
                cli(clone, *clone_args, accepted.record.hex())["record"]
                == accepted.record.hex()
            )
            assert cli(clone, "space-list")["spaces"] == []
            incremental = tmp_path / "incremental-clone"
            cli(incremental, "init")
            mode = (
                "workflow-receive",
                origin + "/incremental",
                "--incremental",
                *clone_args[2:],
                accepted.record.hex(),
            )
            assert (
                cli(incremental, *mode[:-1], genesis.record.hex(), rc=1)["code"]
                == "IntegrityFailure"
            )
            assert object_requests == control_requests == []
            control = remote / "incremental" / "controls" / accepted.record.hex()
            wire = control.read_bytes()
            control.write_bytes(wire[:-1] + bytes([wire[-1] ^ 1]))
            assert cli(incremental, *mode, rc=1)["code"] == "IntegrityFailure"
            assert object_requests == []
            assert control_requests == [
                f"/incremental/controls/{accepted.record.hex()}"
            ]
            control.write_bytes(wire)
            control_requests.clear()
            incremental_connections.clear()
            assert cli(incremental, *mode)["record"] == accepted.record.hex()
            assert len(set(incremental_connections)) == 1
            assert sorted(control_requests) == sorted(
                f"/incremental/controls/{row.identity.hex()}"
                for row in history.controls
            )
            assert set(object_requests) == {
                f"/incremental/objects/{identity.hex()}"
                for identity, _ in history.packet.objects
            }
            assert len(object_requests) == len(history.packet.objects)
            object_requests.clear()
            control_requests.clear()
            control.unlink()
            assert cli(incremental, *mode)["record"] == accepted.record.hex()
            assert object_requests == control_requests == []
            (remote / "incremental" / "history").write_bytes(inline_header)
            legacy = tmp_path / "inline-clone"
            cli(legacy, "init")
            receipt = cli(legacy, *mode)
            assert receipt["record"] == accepted.record.hex()
            assert Counter(object_requests) == {
                f"/incremental/objects/{identity.hex()}": 1
                for identity, _ in history.packet.objects
            }
            assert control_requests == []
            object_requests.clear()
            assert cli(legacy, *mode) == receipt
            assert object_requests == control_requests == []
            assert (
                cli(recipient, *clone_args, accepted.record.hex())["record"]
                == genesis.record.hex()
            )
            status = cli(recipient, "workflow-status")
            assert status["status"] == "Behind" and status["heads"] == [
                accepted.record.hex()
            ]
            preview = cli(
                recipient,
                "workflow-status",
                "--reconcile",
                "--epoch",
                epoch.hex(),
                "--author",
                member.public_key.hex(),
            )
            reconcile = ReconcileIntent.decode_if_reconcile(
                bytes.fromhex(preview["signing_bytes_hex"])
            )
            assert reconcile is not None and reconcile.heads == (accepted.record,)
            confirmation = tmp_path / "advance"
            confirmation.write_bytes(
                SignedReconciliation(
                    reconcile, member.sign_exact(reconcile.signing_bytes())
                ).encode()
            )
            result = cli(recipient, "workflow-accept", confirmation, "--key", "advance")
            assert result["record"] == accepted.record.hex()
            assert result["state"] == accepted.state.hex()
            assert cli(recipient, "workflow-status")["status"] == "Accepted"
            with ReferenceWorkflowStore.open(recipient, REPO) as synced:
                assert synced.offer_history(accepted.record, member) == history
        finally:
            server.shutdown()
            daemon.join(timeout=10)


def test_https_read_ahead_retries_only_missing_exact_objects(tmp_path):
    root, member = (external_signer(tmp_path / name) for name in ("root", "member"))
    authority = authority_epoch(root, REPO, 0, None, [[member.public_key, 7]])
    epoch = verify_authority_bundle(
        repository=REPO, trusted_root=root.public_key, records=(authority,)
    ).heads[0]
    entries = {
        f"{index:02}".encode(): (content.Mode.REGULAR, bytes([index]) * 100)
        for index in range(1, 10)
    }
    entries[b"chunked"] = (
        content.Mode.REGULAR,
        hashlib.shake_256(b"fixture").digest(393216),
    )
    snapshot, frames = state(entries)
    basis = VerifiedBasis(REPO, BasisKind.ACCEPTED, RecordId(b"g" * 32), snapshot)
    offer = tmp_path / "offer"
    with ReferenceWorkflowStore.initialize(tmp_path / "source", REPO) as source:
        source.set_authority(root.public_key, (authority,))
        source.seed(basis, freeze_snapshot(snapshot, frames.get))
        write_incremental(offer, source, basis.record, member)

    paths = content.Verifier(frames.get).snapshot_structure(snapshot)
    first, cut, wrong, slow, other = (
        StoredObjectId(paths[(name,)].content.raw)
        for name in (b"01", b"02", b"03", b"04", b"09")
    )
    requests = []
    interrupt_body = True
    wrong_bytes = True
    delayed = threading.Event()
    release = threading.Event()
    delay_expired = threading.Event()

    class Handler(http.server.SimpleHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            if not self.path.startswith("/objects/"):
                super().do_GET()
                return
            identity = StoredObjectId.from_hex(self.path.removeprefix("/objects/"))
            requests.append(identity)
            if interrupt_body and identity == slow:
                delayed.set()
                if not release.wait(timeout=10):
                    delay_expired.set()
                self.close_connection = True
            elif interrupt_body and identity == cut:
                if not delayed.wait(timeout=10):
                    delay_expired.set()
                self.send_response(200)
                self.send_header("Content-Length", str(len(frames[cut])))
                self.end_headers()
                self.wfile.write(frames[cut][:10])
                self.close_connection = True
            elif wrong_bytes and identity == wrong:
                self.send_response(200)
                self.send_header("Content-Length", str(len(frames[other])))
                self.end_headers()
                self.wfile.write(frames[other])
            else:
                super().do_GET()

    context, cert = _https_context(tmp_path)
    handler = functools.partial(Handler, directory=str(offer))
    destination = tmp_path / "peer"
    ReferenceWorkflowStore.initialize(destination, REPO).close()
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        daemon = threading.Thread(target=server.serve_forever, daemon=True)
        daemon.start()
        url = f"https://127.0.0.1:{server.server_port}"

        def receive(peer):
            with open_incremental(url, ca_file=cert) as (header, fetch):
                return peer.receive_incremental(
                    header,
                    fetch,
                    root=root.public_key,
                    record=basis.record,
                    epoch=epoch,
                )

        try:
            with ReferenceWorkflowStore.open(destination, REPO) as peer:
                with pytest.raises(ContentError) as interrupted:
                    receive(peer)
                assert interrupted.value.code is Code.UNAVAILABLE
            assert delayed.is_set() and not delay_expired.is_set()
            release.set()
            interrupt_body = False
            requests.clear()

            with ReferenceWorkflowStore.open(destination, REPO) as peer:
                assert peer._metadata._files.read(first) == frames[first]
                assert peer._metadata._files.read(cut) is None
                with pytest.raises(ContentError) as rejected:
                    receive(peer)
                assert rejected.value.code is Code.INTEGRITY
            assert first not in requests and cut in requests and wrong in requests
            wrong_bytes = False
            requests.clear()

            with ReferenceWorkflowStore.open(destination, REPO) as peer:
                assert peer._metadata._files.read(cut) == frames[cut]
                assert peer._metadata._files.read(wrong) is None
                assert peer._metadata._files.read(slow) is None
                with peer._metadata._connection() as db:
                    assert (
                        db.execute("SELECT 1 FROM workflow_branch").fetchone() is None
                    )
                retained = {
                    identity
                    for identity in frames
                    if peer._metadata._files.read(identity) is not None
                }
                for identity in retained:
                    (offer / "objects" / identity.hex()).unlink()
                receipt = receive(peer)
                assert receipt.current == basis and receipt.heads == (basis.record,)
                assert Counter(requests) == dict.fromkeys(frames.keys() - retained, 1)
                requests.clear()
                assert receive(peer) == receipt
                assert requests == []
        finally:
            release.set()
            server.shutdown()
            daemon.join(timeout=10)
