"""Expose local reference receipt and acceptance through the normal CLI."""

import argparse
import os
import stat
from pathlib import Path

from .acceptance_reference import SignedAcceptance
from .errors import Code, require
from .identities import RecordId
from .reference_offer_io import read_offer, write_offer
from .reference_workflow_store import ReferenceWorkflowReader, ReferenceWorkflowStore


def configure(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    commands.add_parser(
        "workflow-status", help="show the exact currently accepted reference State"
    )
    offer = commands.add_parser(
        "workflow-offer", help="write a verified reference offer to an absent filename"
    )
    offer.add_argument("record", type=RecordId.from_hex)
    offer.add_argument("destination", type=Path)
    receive = commands.add_parser(
        "workflow-receive",
        help="verify and retain a reference offer without applying files",
    )
    receive.add_argument("source", type=Path)
    accept = commands.add_parser(
        "workflow-accept", help="accept the exact externally signed reference selection"
    )
    accept.add_argument("source", type=Path)
    keys = accept.add_mutually_exclusive_group(required=True)
    keys.add_argument("--key", type=os.fsencode)
    keys.add_argument("--key-hex", type=bytes.fromhex, dest="key")


def _acceptance(path: Path) -> SignedAcceptance:
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode) and 1 <= info.st_size <= 1024,
            Code.INVALID_CONTENT,
            "expected a bounded signed acceptance file",
        )
        return SignedAcceptance.decode(stream.read(1025))


def run(args: argparse.Namespace) -> dict[str, object]:
    if args.profile != "reference-workflow":
        raise ValueError("workflow commands require --profile reference-workflow")
    if args.command == "workflow-status":
        with ReferenceWorkflowReader.open(args.store, args.repository) as reader:
            basis = reader.accepted()
        return {
            "status": "Accepted",
            "record": basis.record.hex(),
            "state": basis.state.hex(),
        }
    with ReferenceWorkflowStore.open(args.store, args.repository) as store:
        if args.command == "workflow-offer":
            write_offer(args.destination, store.offer(args.record))
            return {"status": "Offered", "record": args.record.hex()}
        if args.command == "workflow-receive":
            record = store.receive(read_offer(args.source))
            return {"status": "Received", "record": record.hex()}
        if args.command == "workflow-accept":
            basis = store.accept(args.key, _acceptance(args.source))
            return {
                "status": "Accepted",
                "record": basis.record.hex(),
                "state": basis.state.hex(),
            }
    raise ValueError("unknown reference workflow command")
