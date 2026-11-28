"""Expose local reference receipt and acceptance through the normal CLI."""

import argparse
import os
import stat
from pathlib import Path

from .acceptance_reference import SignedAcceptance
from .authority_bundle import EpochId
from .candidate_reference import BasisKind, TopicId, VerifiedBasis
from .errors import Code, require
from .identities import CaptureId, RecordId, SnapshotId, WorkspaceId
from .ignore_inspection import ignore_path
from .public_projection import Selection
from .reference_acceptance import MAX_BYTES, ComposedIntent, SignedComposition
from .reference_https import fetch_artifact
from .reference_offer_io import (
    read_bootstrap,
    read_bootstrap_stream,
    read_offer,
    read_offer_stream,
    write_bootstrap,
    write_offer,
)
from .reference_workflow_store import ReferenceWorkflowReader, ReferenceWorkflowStore
from .signing_provider import ExternalEd25519Signer
from .ssh_agent_signer import ssh_agent_signer


def _keys(command: argparse.ArgumentParser) -> None:
    keys = command.add_mutually_exclusive_group(required=True)
    keys.add_argument("--key", type=os.fsencode)
    keys.add_argument("--key-hex", type=bytes.fromhex, dest="key")


def configure(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    status = commands.add_parser(
        "workflow-status", help="show the accepted State or preview exact selections"
    )
    status.add_argument("--select", action="append", type=RecordId.from_hex, default=[])
    status.add_argument("--epoch", type=EpochId.from_hex)
    status.add_argument("--author", type=bytes.fromhex)
    trust = commands.add_parser(
        "workflow-pin-authority", help="verify and pin a reference authority bundle"
    )
    trust.add_argument("root", type=bytes.fromhex)
    trust.add_argument("epochs", type=Path, nargs="+")
    seed = commands.add_parser(
        "workflow-seed",
        help="initialize the agreed public basis from an exact local Save",
    )
    seed.add_argument("space", type=WorkspaceId.from_hex)
    seed.add_argument("--save", required=True, type=int)
    seed.add_argument("--record", required=True, type=RecordId.from_hex)
    reserve = commands.add_parser(
        "workflow-reserve",
        help="reserve a Save projection and return exact signing bytes",
    )
    reserve.add_argument("space", type=WorkspaceId.from_hex)
    reserve.add_argument("--save", required=True, type=int)
    reserve.add_argument("--topic", required=True, type=TopicId.from_hex)
    reserve.add_argument("--previous", type=RecordId.from_hex)
    reserve.add_argument("--basis", required=True, type=RecordId.from_hex)
    reserve.add_argument("--basis-state", required=True, type=SnapshotId.from_hex)
    reserve.add_argument("--revision-basis", action="store_true")
    reserve.add_argument("--epoch", required=True, type=EpochId.from_hex)
    reserve.add_argument("--author", required=True, type=bytes.fromhex)
    reserve.add_argument("--choose", action="append", type=os.fsencode, default=[])
    reserve.add_argument("--delete", action="append", type=os.fsencode, default=[])
    _keys(reserve)
    sign = commands.add_parser(
        "workflow-publish",
        help="finish a previously reserved publication with an external signature",
    )
    sign.add_argument("space", type=WorkspaceId.from_hex)
    sign.add_argument("--author", required=True, type=bytes.fromhex)
    provider = sign.add_mutually_exclusive_group(required=True)
    provider.add_argument("--signature", type=Path)
    provider.add_argument(
        "--signer-socket", type=Path, help="explicit local SSH signer socket"
    )
    _keys(sign)
    offer = commands.add_parser(
        "workflow-offer", help="write a verified reference offer to an absent filename"
    )
    offer.add_argument("record", type=RecordId.from_hex)
    offer.add_argument("destination", type=Path)
    offer.add_argument(
        "--bootstrap", action="store_true", help="offer the signed initial basis"
    )
    offer.add_argument("--author", type=bytes.fromhex)
    offer.add_argument("--signer-socket", type=Path)
    receive = commands.add_parser(
        "workflow-receive",
        help="verify and retain an exact file or HTTPS artifact",
    )
    receive.add_argument("source")
    receive.add_argument(
        "--record", type=RecordId.from_hex, help="expected exact record"
    )
    receive.add_argument(
        "--root", type=bytes.fromhex, help="independently pinned bootstrap root"
    )
    receive.add_argument(
        "--epoch", type=EpochId.from_hex, help="independently pinned bootstrap epoch"
    )
    receive.add_argument("--ca-file", type=Path)
    accept = commands.add_parser(
        "workflow-accept", help="accept the exact externally signed reference selection"
    )
    accept.add_argument("source", type=Path)
    accept.add_argument(
        "--signature",
        type=Path,
        help="detached signature when SOURCE is a composed intent",
    )
    _keys(accept)


def _small_file(path: Path, limit: int) -> bytes:
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode) and 1 <= info.st_size <= limit,
            Code.INVALID_CONTENT,
            "expected a bounded regular workflow file",
        )
        raw = stream.read(limit + 1)
        require(len(raw) == info.st_size, Code.INTEGRITY, "workflow input size changed")
        return raw


def _reserve(
    store: ReferenceWorkflowStore, args: argparse.Namespace
) -> dict[str, object]:
    basis = VerifiedBasis(
        args.repository,
        BasisKind.REVISION if args.revision_basis else BasisKind.ACCEPTED,
        args.basis,
        args.basis_state,
    )
    choices = tuple(Selection(ignore_path(path)) for path in args.choose) + tuple(
        Selection(ignore_path(path), delete=True) for path in args.delete
    )
    intent = store.reserve(
        CaptureId(args.space, args.save),
        args.key,
        topic=args.topic,
        previous=args.previous,
        basis=basis,
        selections=choices,
        epoch=args.epoch,
        author=args.author,
    )
    return {"status": "Reserved", "signing_bytes_hex": intent.signing_bytes().hex()}


def _provider(args: argparse.Namespace) -> ExternalEd25519Signer:
    if args.signer_socket is not None:
        return ssh_agent_signer(args.signer_socket, args.author)
    return ExternalEd25519Signer(args.author, lambda _: _small_file(args.signature, 64))


def _receive(
    store: ReferenceWorkflowStore, args: argparse.Namespace
) -> dict[str, object]:
    online = args.source.startswith("https://")
    if not online and ("://" in args.source or args.ca_file is not None):
        raise ValueError("use an HTTPS URL for network receipt")
    if online and args.record is None:
        raise ValueError("HTTPS receipt requires --record")
    if args.root is not None or args.epoch is not None:
        if args.root is None or args.epoch is None or args.record is None:
            raise ValueError("bootstrap requires --root, --epoch and --record")
        artifact = (
            fetch_artifact(args.source, read_bootstrap_stream, ca_file=args.ca_file)
            if online
            else read_bootstrap(Path(args.source))
        )
        basis = store.receive_bootstrap(
            artifact, root=args.root, record=args.record, epoch=args.epoch
        )
        return {
            "status": "Bootstrapped",
            "record": basis.record.hex(),
            "state": basis.state.hex(),
        }
    offer = (
        fetch_artifact(args.source, read_offer_stream, ca_file=args.ca_file)
        if online
        else read_offer(Path(args.source))
    )
    record = store.receive(offer, expected=args.record)
    return {"status": "Received", "record": record.hex()}


def run(args: argparse.Namespace) -> dict[str, object]:
    if args.profile != "reference-workflow":
        raise ValueError("workflow commands require --profile reference-workflow")
    if args.command == "workflow-status":
        with ReferenceWorkflowReader.open(args.store, args.repository) as reader:
            if args.select:
                if (args.epoch is None) != (args.author is None):
                    raise ValueError("signing requires both --epoch and --author")
                preview = reader.preview_selection(tuple(args.select))
                reply: dict[str, object] = {
                    "status": preview.normalized.status,
                    "parent": preview.parent.record.hex(),
                    "parent_state": preview.parent.state.hex(),
                    "selected": [identity.hex() for identity in preview.selected],
                }
                if preview.normalized.reason:
                    reply["reason"] = preview.normalized.reason
                if preview.normalized.conflicts:
                    reply["conflicts"] = [
                        [part.hex() for part in conflict.path]
                        for conflict in preview.normalized.conflicts
                    ]
                if preview.state is not None:
                    reply["state"] = preview.state.hex()
                    reply["changes"] = [
                        {"path": os.fsdecode(raw), "path_hex": raw.hex()}
                        for path in preview.changes
                        for raw in (b"/".join(path),)
                    ]
                    if args.epoch is not None:
                        intent = ComposedIntent(
                            preview.parent,
                            preview.selected,
                            preview.state,
                            args.epoch,
                            args.author,
                        )
                        reply["signing_bytes_hex"] = intent.signing_bytes().hex()
                return reply
            if args.epoch is not None or args.author is not None:
                raise ValueError("signing requires --select")
            basis = reader.accepted()
        return {
            "status": "Accepted",
            "record": basis.record.hex(),
            "state": basis.state.hex(),
        }
    with ReferenceWorkflowStore.open(args.store, args.repository) as store:
        if args.command == "workflow-pin-authority":
            require(
                len(args.epochs) <= 128, Code.RESOURCE_LIMIT, "authority epoch budget"
            )
            store.set_authority(
                args.root, tuple(_small_file(path, 65536) for path in args.epochs)
            )
            return {"status": "Pinned"}
        if args.command == "workflow-seed":
            basis = store.seed_save(CaptureId(args.space, args.save), args.record)
            return {
                "status": "Accepted",
                "record": basis.record.hex(),
                "state": basis.state.hex(),
            }
        if args.command == "workflow-reserve":
            return _reserve(store, args)
        if args.command == "workflow-publish":
            candidate = store.publish(args.space, args.key, _provider(args))
            return {
                "status": "Published",
                "record": candidate.identity.hex(),
                "state": candidate.intent.state.hex(),
            }
        if args.command == "workflow-offer":
            if args.bootstrap:
                if args.author is None or args.signer_socket is None:
                    raise ValueError(
                        "bootstrap offer requires --author and --signer-socket"
                    )
                signer = ssh_agent_signer(args.signer_socket, args.author)
                write_bootstrap(
                    args.destination, store.offer_bootstrap(args.record, signer)
                )
            else:
                if args.author is not None or args.signer_socket is not None:
                    raise ValueError("offer signer options require --bootstrap")
                write_offer(args.destination, store.offer(args.record))
            return {"status": "Offered", "record": args.record.hex()}
        if args.command == "workflow-receive":
            return _receive(store, args)
        if args.command == "workflow-accept":
            raw = _small_file(args.source, MAX_BYTES)
            signed = (
                SignedComposition(
                    ComposedIntent.decode(raw), _small_file(args.signature, 64)
                )
                if args.signature is not None
                else SignedComposition.decode_if_composed(raw)
                or SignedAcceptance.decode(raw)
            )
            basis = store.accept(args.key, signed)
            return {
                "status": "Accepted",
                "record": basis.record.hex(),
                "state": basis.state.hex(),
            }
    raise ValueError("unknown reference workflow command")
