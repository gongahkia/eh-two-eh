"""CLI for carrying exact private Saves between an owner's offline devices."""

import argparse
from pathlib import Path

from .archive_artifact import open_archive
from .archive_coverage import CiphertextId
from .archive_crypto import ArchiveScope
from .cli_backup import _recovery_key
from .errors import Code, require
from .governed_workflow_store import GovernedWorkflowReader, GovernedWorkflowStore
from .identities import RepositoryId
from .object_files import checked_path
from .private_exchange import (
    export_save,
    freeze_save,
    install_save,
    origin_of,
    transfer_scope,
    verify_transfer,
)
from .reference_workflow_cli import _public_key
from .save_reference import SaveReference
from .ssh_agent_signer import ssh_agent_signer


def configure(parser: argparse.ArgumentParser) -> None:
    modes = parser.add_subparsers(dest="private_mode", required=True, metavar="MODE")
    identity = modes.add_parser("id", help="show this private recipient repository")
    export = modes.add_parser("export", help="encrypt one exact private Save")
    receive = modes.add_parser("receive", help="retain a verified private Save")
    origin = modes.add_parser("origin", help="check the origin of a received Save")
    for mode in (identity, export, receive, origin):
        mode.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    for mode in (export, origin):
        mode.add_argument("save", type=SaveReference.parse, metavar="REFERENCE")
    for mode in (export, receive):
        mode.add_argument("transfer", type=Path, metavar="DIRECTORY")
        mode.add_argument(
            "--recovery-key", type=Path, required=True, help="separately held key file"
        )
        mode.add_argument(
            "--receipt-key",
            type=_public_key,
            required=True,
            help="trusted sender's Ed25519 key or OpenSSH .pub file",
        )
    export.add_argument("--recipient", type=RepositoryId.from_hex, required=True)
    export.add_argument("--signer-socket", type=Path, required=True)
    receive.add_argument(
        "--manifest",
        type=CiphertextId.from_hex,
        required=True,
        help="independently confirmed transfer manifest",
    )


def _paths(args: argparse.Namespace) -> tuple[Path, Path]:
    transfer = checked_path(args.transfer.absolute())
    key = checked_path(args.recovery_key.absolute())
    if transfer in (key, *key.parents) or key in transfer.parents:
        raise ValueError("keep the recovery key outside the transfer directory")
    if any(
        root in (path, *path.parents)
        for root in (args.context_root, args.store.parent)
        for path in (transfer, key)
    ):
        raise ValueError(
            "place the transfer and recovery key outside the workspace and its private store"
        )
    return transfer, key


def run(args: argparse.Namespace) -> dict[str, object]:
    repository = args.repository
    if args.private_mode == "id":
        return {"status": "Private recipient", "recipient": repository.hex()}
    if args.private_mode == "origin":
        with GovernedWorkflowReader.open(args.store, repository) as reader:
            source, sender, proof = origin_of(reader._metadata, args.save)
        return {
            "status": "Private Save origin",
            "reference": str(args.save),
            "origin": str(source),
            "receipt_key": sender.hex(),
            "origin_parent": None if proof is None else proof.origin.parent,
            "signed_origin_verified": proof is not None,
        }

    transfer, key = _paths(args)

    def load_key(scope: ArchiveScope) -> bytes:
        return _recovery_key(key, scope, create=False)

    if args.private_mode == "export":
        with GovernedWorkflowReader.open(args.store, repository) as reader:
            origin, packet = freeze_save(reader._metadata, args.save, args.recipient)
        if not transfer.exists():
            scope = transfer_scope(repository, args.recipient)
            signer = ssh_agent_signer(args.signer_socket, args.receipt_key)
            recovery = _recovery_key(key, scope, create=True)
            export_save(transfer, scope, origin, packet, recovery, signer)
        with open_archive(transfer) as artifact:
            manifest = artifact.completion.manifest
            proof, exported = verify_transfer(
                artifact,
                manifest=manifest,
                recipient=args.recipient,
                signer=args.receipt_key,
                load_key=load_key,
            )
        require(
            proof.origin == origin and exported == packet,
            Code.INTEGRITY,
            "directory already contains another private Save transfer",
        )
        return {
            "status": "Private Save exported",
            "transfer": str(transfer),
            "origin": str(origin.source),
            "recipient": args.recipient.hex(),
            "manifest": manifest.hex(),
            "receipt_key": args.receipt_key.hex(),
        }

    with open_archive(transfer) as artifact:
        proof, packet = verify_transfer(
            artifact,
            manifest=args.manifest,
            recipient=repository,
            signer=args.receipt_key,
            load_key=load_key,
        )
    with GovernedWorkflowStore.open(args.store, repository) as store:
        local = install_save(store._metadata, proof, packet)
    return {
        "status": "Private Save received",
        "reference": str(local),
        "origin": str(proof.origin.source),
        "origin_parent": proof.origin.parent,
        "receipt_key": proof.signer.hex(),
        "signed_origin_verified": True,
    }
