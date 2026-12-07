"""Expose local reference receipt and acceptance through the normal CLI."""

import argparse
import base64
import os
import stat
from dataclasses import replace
from pathlib import Path
from typing import BinaryIO

from . import codec
from .acceptance_reference import AcceptanceIntent
from .authority_bundle import EpochId
from .candidate_reference import BasisKind, SignedCandidate, TopicId, VerifiedBasis
from .clone_reference import CloneReference
from .errors import Code, ContentError, require
from .governed_workflow_store import GovernedWorkflowReader, GovernedWorkflowStore
from .identities import CaptureId, RecordId, SnapshotId, WorkspaceId
from .ignore_inspection import ignore_path
from .local_inspection import compare_observed_states, diff_cursor
from .membership_receipt import MAX_BYTES as MAX_MEMBERSHIP_RECEIPT_BYTES
from .public_projection import Selection
from .publication_reference import PublicationReference, publication_digest
from .reference_acceptance import MAX_BYTES as MAX_COMPOSED_BYTES
from .reference_acceptance import ComposedIntent
from .reference_history import accepted_envelope
from .reference_history_io import read_history, read_history_stream, write_history
from .reference_https import fetch_artifact
from .reference_incremental_io import open_incremental, write_incremental
from .reference_offer_io import (
    read_bootstrap,
    read_bootstrap_stream,
    read_offer,
    read_offer_stream,
    write_bootstrap,
    write_checked_file,
    write_offer,
)
from .reference_reconcile import MAX_RECONCILE_BYTES, ReconcileIntent
from .reference_workflow_store import ReferenceWorkflowReader, ReferenceWorkflowStore
from .review_policy import DecisionKind
from .review_reference import ReviewStatement
from .review_workflow_store import (
    InactiveReviewAuthor,
    RequiredReview,
    ReviewWorkflowReader,
    ReviewWorkflowStore,
)
from .save_reference import SaveReference, verify_retained_reference
from .signing_provider import ExternalEd25519Signer
from .ssh_agent_signer import (
    OPENSSH_ED25519_PREFIX,
    openssh_fingerprint,
    ssh_agent_signer,
)
from .transfer_progress import TransferProgress, progress_argument
from .workflow_inbox import inbox, known_integrations

_AUTHOR_HELP = "signer's Ed25519 public key as hex or an OpenSSH .pub file"
_SOCKET_HELP = "absolute path to the local SSH agent socket"


def _keys(command: argparse.ArgumentParser) -> None:
    keys = command.add_mutually_exclusive_group(required=True)
    keys.add_argument("--key", type=os.fsencode)
    keys.add_argument("--key-hex", type=bytes.fromhex, dest="key")


def configure[P: argparse.ArgumentParser](
    commands: argparse._SubParsersAction[P], *, explicit: bool
) -> None:
    status = commands.add_parser(
        "workflow-status", help="show the accepted State or preview exact selections"
    )
    status.add_argument("--select", action="append", type=RecordId.from_hex, default=[])
    status.add_argument(
        "--reconcile",
        action="store_true",
        help="preview the exact known accepted-head join",
    )
    status.add_argument(
        "--choose", action="append", type=os.fsencode, default=[], metavar="PATH=HEAD"
    )
    status.add_argument("--epoch", type=EpochId.from_hex)
    status.add_argument("--author", type=_public_key, help=_AUTHOR_HELP)
    status.add_argument(
        "--write-intent",
        type=Path,
        metavar="FILE",
        help="write the exact acceptance intent for signing",
    )
    status.add_argument(
        "--write-proposal",
        type=Path,
        metavar="FILE",
        help="write the exact reconciliation proposal for review",
    )
    if not explicit:
        reconcile = commands.add_parser(
            "reconcile", help="review and join competing accepted team versions"
        )
        reconcile.set_defaults(reconcile=True, select=[], epoch=None)
        reconcile.add_argument(
            "--choose",
            action="append",
            type=os.fsencode,
            default=[],
            metavar="PATH=HEAD",
            help="choose a version for each conflicting file",
        )
        reconcile.add_argument("--author", type=_public_key, help=_AUTHOR_HELP)
        export = reconcile.add_mutually_exclusive_group()
        export.add_argument(
            "--write-proposal",
            type=Path,
            metavar="FILE",
            help="write the exact join proposal for an independent reviewer",
        )
        export.add_argument(
            "--write-intent",
            type=Path,
            metavar="FILE",
            help="write the acceptance intent once the proposal is approved",
        )
        queue = commands.add_parser(
            "inbox", help="find unsigned handoffs and proposals awaiting review"
        )
        queue.add_argument(
            "--limit",
            type=int,
            default=10,
            help="show up to this many entries per list (1–100)",
        )
        queue.add_argument(
            "--after-prepared", type=PublicationReference.parse, metavar="REFERENCE"
        )
        queue.add_argument("--after-proposal", type=RecordId.from_hex, metavar="RECORD")
        catch_up = commands.add_parser(
            "catch-up", help="bring shared review up to the newest received record"
        )
        catch_up.add_argument(
            "--record", type=RecordId.from_hex, help="exact received record to select"
        )
        catch_up.add_argument("--author", type=_public_key, help=_AUTHOR_HELP)
        catch_up.add_argument("--signer-socket", type=Path, help=_SOCKET_HELP)
        team = commands.add_parser(
            "team", help="manage signing roles and membership delivery receipts"
        )
        actions = team.add_subparsers(dest="action", required=True)
        init = actions.add_parser("init", help="start shared history")
        init.add_argument(
            "--publisher",
            required=True,
            action="append",
            type=_public_key,
            help="publisher's Ed25519 public key or OpenSSH .pub file (repeat for each publisher)",
        )
        init.add_argument(
            "--reviewer",
            required=True,
            action="append",
            type=_public_key,
            help="accepting reviewer's Ed25519 public key or OpenSSH .pub file (repeat for more reviewers)",
        )
        init.add_argument(
            "--root",
            type=_public_key,
            help="authority signing key (default: first reviewer)",
        )
        for action, help_text in (
            ("add", "authorize one publisher"),
            ("revoke", "remove one publisher's authorization"),
        ):
            update = actions.add_parser(action, help=help_text)
            update.add_argument(
                "--publisher", required=True, type=_public_key, help=_AUTHOR_HELP
            )
        replacement = actions.add_parser(
            "replace-reviewer",
            help="replace an accepting reviewer using the authority key",
        )
        for option in ("--old", "--new"):
            replacement.add_argument(
                option, required=True, type=_public_key, metavar="KEY.pub"
            )
        for action_parser in actions.choices.values():
            action_parser.add_argument(
                "--signer-socket",
                required=True,
                type=Path,
                help="absolute SSH agent socket holding the authority key",
            )
        ack = actions.add_parser(
            "acknowledge", help="sign a receipt for a verified membership update"
        )
        ack.add_argument("destination", type=Path, metavar="FILE")
        trust_arguments(ack, required=True)
        ack.add_argument("--author", required=True, type=_public_key, help=_AUTHOR_HELP)
        ack.add_argument("--signer-socket", required=True, type=Path, help=_SOCKET_HELP)
        record = actions.add_parser(
            "record-receipt",
            help="verify and retain a teammate's signed membership receipt",
        )
        record.add_argument("source", type=Path, metavar="FILE")
        actions.add_parser(
            "receipts", help="show who has confirmed the current membership update"
        )
        for action_parser in actions.choices.values():
            action_parser.add_argument(
                "--json",
                action="store_true",
                default=argparse.SUPPRESS,
                help="emit versioned JSON",
            )
        invite = commands.add_parser(
            "invite",
            help="offer the current accepted history and print its clone trust reference",
        )
        invite.add_argument("destination", type=Path, metavar="DIRECTORY")
        invite.add_argument(
            "--record",
            type=RecordId.from_hex,
            help="offer a specific verified accepted record (default: local selection)",
        )
        invite.add_argument(
            "--author", required=True, type=_public_key, help=_AUTHOR_HELP
        )
        invite.add_argument(
            "--signer-socket", required=True, type=Path, help=_SOCKET_HELP
        )
        invite.set_defaults(
            history=True, incremental=True, bootstrap=False, compact=False
        )
        share = commands.add_parser(
            "share", help="publish selected paths from one private Save"
        )
        share.add_argument(
            "save",
            type=_share_source,
            metavar="SAVE",
            help="private Save number or exact yc2 reference in the selected Space",
        )
        share.add_argument("paths", nargs="*", type=os.fsencode, metavar="PATH")
        share.add_argument(
            "--delete", action="append", default=[], type=os.fsencode, metavar="PATH"
        )
        share.add_argument("--space", type=WorkspaceId.from_hex)
        share.add_argument(
            "--author", required=True, type=_public_key, help=_AUTHOR_HELP
        )
        share_mode = share.add_mutually_exclusive_group(required=True)
        share_mode.add_argument("--signer-socket", type=Path, help=_SOCKET_HELP)
        share_mode.add_argument(
            "--prepare",
            action="store_true",
            help="prepare an exact publication for a signer using the same Store",
        )
        share.add_argument(
            "--offer",
            type=Path,
            metavar="FILE",
            help="write the signed revision to one offer file for peer exchange",
        )
        _keys(share)
        publish = commands.add_parser(
            "publish", help="inspect or sign a prepared publication from this Store"
        )
        publish.add_argument(
            "publication", metavar="REFERENCE", type=PublicationReference.parse
        )
        publish.add_argument("--signer-socket", type=Path, help=_SOCKET_HELP)
        publish.add_argument(
            "--offer",
            type=Path,
            metavar="FILE",
            help="write the signed revision to one offer file",
        )
        publish.add_argument("--limit", type=int, default=1000)
        publish.add_argument("--after-path-hex", type=diff_cursor, default=())
        publish.set_defaults(space=None)
        for exporter in (share, publish):
            exporter.add_argument(
                "--compact",
                action="store_true",
                help="omit objects from the exact publication base in --offer FILE",
            )
        preview = commands.add_parser(
            "preview", help="inspect selected revisions before accepting them"
        )
        preview.add_argument(
            "select", nargs="*", metavar="RECORD", type=RecordId.from_hex
        )
        preview.add_argument(
            "--choose",
            action="append",
            type=os.fsencode,
            default=[],
            metavar="PATH=RECORD",
            help="take a selected revision at one conflict path",
        )
        preview.add_argument(
            "--resolution",
            type=Path,
            metavar="FILE",
            help="inspect an exact resolution proposal",
        )
        preview.add_argument("--author", type=_public_key, help=_AUTHOR_HELP)
        exports = preview.add_mutually_exclusive_group()
        exports.add_argument("--write-intent", type=Path, metavar="FILE")
        exports.add_argument(
            "--write-proposal",
            type=Path,
            metavar="FILE",
            help="write the exact resolution for an independent reviewer",
        )
        preview.add_argument(
            "--published",
            action="store_true",
            help="inspect one signed revision against its publication base",
        )
        preview.add_argument("--limit", type=int, default=1000)
        preview.add_argument("--after-path-hex", type=diff_cursor, default=())
        preview.set_defaults(epoch=None, reconcile=False)
    trust = commands.add_parser(
        "workflow-pin-authority", help="verify and pin a reference authority bundle"
    )
    trust.add_argument("root", type=bytes.fromhex)
    trust.add_argument("epochs", type=Path, nargs="+")
    seed = commands.add_parser(
        "workflow-seed",
        help="initialize the agreed public basis from an exact local Save",
    )
    space = "space" if explicit else "--space"
    seed.add_argument(space, type=WorkspaceId.from_hex)
    seed.add_argument("--save", required=True, type=int)
    seed.add_argument("--record", required=True, type=RecordId.from_hex)
    reserve = commands.add_parser(
        "workflow-reserve",
        help="reserve a Save projection and return exact signing bytes",
    )
    reserve.add_argument(space, type=WorkspaceId.from_hex)
    reserve.add_argument("--save", required=True, type=int)
    reserve.add_argument("--topic", required=True, type=TopicId.from_hex)
    reserve.add_argument("--previous", type=RecordId.from_hex)
    reserve.add_argument("--basis", required=True, type=RecordId.from_hex)
    reserve.add_argument("--basis-state", required=True, type=SnapshotId.from_hex)
    reserve.add_argument("--revision-basis", action="store_true")
    reserve.add_argument("--epoch", required=True, type=EpochId.from_hex)
    reserve.add_argument("--author", required=True, type=_public_key, help=_AUTHOR_HELP)
    reserve.add_argument("--choose", action="append", type=os.fsencode, default=[])
    reserve.add_argument("--delete", action="append", type=os.fsencode, default=[])
    _keys(reserve)
    sign = commands.add_parser(
        "workflow-publish",
        help="finish a previously reserved publication with an external signature",
    )
    sign.add_argument(space, type=WorkspaceId.from_hex)
    sign.add_argument("--author", required=True, type=_public_key, help=_AUTHOR_HELP)
    provider = sign.add_mutually_exclusive_group(required=True)
    provider.add_argument("--signature", type=Path)
    provider.add_argument("--signer-socket", type=Path, help=_SOCKET_HELP)
    _keys(sign)
    offer = commands.add_parser(
        "workflow-offer", help="write a verified reference offer to an absent filename"
    )
    offer.add_argument("record", type=RecordId.from_hex)
    offer.add_argument("destination", type=Path)
    mode = offer.add_mutually_exclusive_group()
    mode.add_argument(
        "--bootstrap", action="store_true", help="offer the signed initial basis"
    )
    mode.add_argument(
        "--history", action="store_true", help="offer the verified accepted history"
    )
    mode.add_argument(
        "--compact",
        action="store_true",
        help="offer only revision objects absent from its exact publication base",
    )
    offer.add_argument(
        "--incremental",
        action="store_true",
        help="write a history directory with addressable objects",
    )
    offer.add_argument("--author", type=_public_key, help=_AUTHOR_HELP)
    offer.add_argument("--signer-socket", type=Path, help=_SOCKET_HELP)
    receive = commands.add_parser(
        "workflow-receive" if explicit else "receive",
        aliases=[] if explicit else ["workflow-receive"],
        help="retain a signed revision or invitation",
    )
    receive.add_argument(
        "source",
        help="a revision offer file or a history invitation directory or HTTPS location",
    )
    receive.add_argument(
        "--history", action="store_true", help="admit an accepted history pack"
    )
    receive.add_argument(
        "--incremental",
        action="store_true",
        help="receive only missing objects from a history directory",
    )
    receive.add_argument(
        "--record", type=RecordId.from_hex, help="expected exact record"
    )
    receive.add_argument(
        "--root", type=bytes.fromhex, help="independently pinned authority root"
    )
    receive.add_argument(
        "--epoch", type=EpochId.from_hex, help="independently pinned authority epoch"
    )
    receive.add_argument("--ca-file", type=Path)
    progress_argument(receive)
    receive.add_argument(
        "--policy",
        type=RecordId.from_hex,
        help="independently pinned policy for governed history",
    )
    trust_arguments(receive)
    accept = commands.add_parser(
        "workflow-accept" if explicit else "accept",
        aliases=[] if explicit else ["workflow-accept"],
        help="accept the exact externally signed reference selection",
    )
    accept.add_argument("source", type=Path)
    provider = accept.add_mutually_exclusive_group()
    provider.add_argument(
        "--signature",
        type=Path,
        help="detached signature when SOURCE is an unsigned intent",
    )
    provider.add_argument("--signer-socket", type=Path, help=_SOCKET_HELP)
    _keys(accept)
    policy = commands.add_parser(
        "workflow-policy", help="install a signed review policy"
    )
    policy.add_argument("source", type=Path)
    provider = policy.add_mutually_exclusive_group(required=True)
    provider.add_argument("--signature", type=Path)
    provider.add_argument("--signer-socket", type=Path, help=_SOCKET_HELP)
    review = commands.add_parser(
        "workflow-review" if explicit else "review",
        aliases=[] if explicit else ["workflow-review"],
        help="sign or preview a decision on an exact selection",
    )
    review.add_argument("decision", type=DecisionKind, choices=tuple(DecisionKind))
    target = review.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--select",
        action="append",
        type=RecordId.from_hex,
        metavar="RECORD",
        help="repeat once for each record in the selection you previewed",
    )
    target.add_argument(
        "--reconcile",
        type=Path,
        metavar="PROPOSAL",
        help="review an exact governed join proposal",
    )
    target.add_argument(
        "--resolution",
        type=Path,
        metavar="PROPOSAL",
        help="review an exact proposal conflict resolution",
    )
    review.add_argument("--author", type=_public_key, required=True, help=_AUTHOR_HELP)
    review.add_argument("--serial", type=int, default=0)
    review.add_argument("--parent", action="append", type=RecordId.from_hex, default=[])
    review.add_argument("--clears", type=RecordId.from_hex)
    provider = review.add_mutually_exclusive_group()
    provider.add_argument("--signature", type=Path)
    provider.add_argument("--signer-socket", type=Path, help=_SOCKET_HELP)


def _small_file(path: Path, limit: int, *, parent: int | None = None) -> bytes:
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent), "rb"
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


def trust_arguments(parser: argparse.ArgumentParser, *, required: bool = False) -> None:
    trust = parser.add_mutually_exclusive_group(required=required)
    trust.add_argument(
        "--trust",
        type=CloneReference.parse,
        metavar="REFERENCE",
        help="exact trust reference received separately from the invitation",
    )
    trust.add_argument(
        "--trust-file",
        dest="trust",
        type=lambda path: CloneReference.parse(
            _small_file(Path(path), 1024).decode("ascii").strip()
        ),
        metavar="FILE",
        help="local file containing the independently delivered trust reference",
    )


def _public_key(value: str) -> bytes:
    if not value.endswith(".pub"):
        key = bytes.fromhex(value)
        if len(key) != 32:
            raise ValueError(
                "expected a 32-byte Ed25519 public key or OpenSSH .pub file"
            )
        return key
    lines = _small_file(Path(value), 8192).strip().splitlines()
    fields = lines[0].split(maxsplit=2) if len(lines) == 1 else []
    if len(fields) < 2 or fields[0] != b"ssh-ed25519":
        raise ValueError("expected a single OpenSSH Ed25519 public key")
    raw = base64.b64decode(fields[1], validate=True)
    prefix = OPENSSH_ED25519_PREFIX
    if len(raw) != len(prefix) + 32 or not raw.startswith(prefix):
        raise ValueError("invalid OpenSSH Ed25519 public key")
    return raw[len(prefix) :]


def _share_source(value: str) -> int | SaveReference:
    try:
        return SaveReference.parse(value) if value.startswith("yc2:") else int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "expected a Save number or an exact yc2 reference"
        ) from error


def _export_preview(
    args: argparse.Namespace, result: dict[str, object]
) -> dict[str, object]:
    if args.write_proposal is not None:
        path, field, receipt = args.write_proposal, "review_intent_hex", "proposal_file"
    else:
        path, field, receipt = args.write_intent, "signing_bytes_hex", "intent_file"
    if path is None or field not in result:
        return result
    wire = result[field]
    assert isinstance(wire, str)
    raw = bytes.fromhex(wire)

    def write(stream: BinaryIO) -> None:
        stream.write(raw)

    def same(parent: int) -> bool:
        return _small_file(Path(path.name), MAX_RECONCILE_BYTES, parent=parent) == raw

    write_checked_file(path, write, same)
    result[receipt] = str(path)
    if (
        args.requested_command in ("preview", "reconcile")
        and args.write_proposal is not None
    ):
        result["review_status"] = result["status"]
        result["status"] = "ProposalPrepared"
    return result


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


def _published_receipt(
    store: ReferenceWorkflowStore,
    candidate: SignedCandidate,
    offer: Path | None,
    *,
    compact: bool,
) -> dict[str, object]:
    if offer is not None:
        write_offer(offer, store.offer(candidate.identity, compact=compact))
    return {
        "status": "Published",
        "record": candidate.identity.hex(),
        "state": candidate.intent.state.hex(),
        "basis": candidate.intent.basis.record.hex(),
        "offer": None if offer is None else str(offer),
        **({"compact_offer": True} if compact else {}),
    }


def _publish_handoff(
    reader_type: type[ReferenceWorkflowReader],
    store_type: type[ReferenceWorkflowStore],
    args: argparse.Namespace,
) -> dict[str, object]:
    reference: PublicationReference = args.publication
    signing = args.signer_socket is not None
    if args.compact and args.offer is None:
        raise ValueError("--compact requires --offer FILE")
    if args.offer is not None and not signing:
        raise ValueError(
            "--offer requires --signer-socket to publish the prepared revision"
        )
    if signing and (args.limit != 1000 or args.after_path_hex):
        raise ValueError("diff pagination applies only when inspecting the publication")
    with reader_type.open(args.store, args.repository) as reader:
        intent = reader.prepared_publication(reference)
        if not signing:
            return {
                "status": "PublicationPreview",
                "basis": intent.basis.record.hex(),
                "state": intent.state.hex(),
                "epoch": intent.epoch.hex(),
                "author_fingerprint": openssh_fingerprint(intent.author),
                "comparison": compare_observed_states(
                    reader,
                    intent.basis.state,
                    intent.state,
                    None,
                    args.limit,
                    args.after_path_hex,
                ),
            }
    with store_type.open(args.store, args.repository) as store:
        signed = store.publish(
            reference.space,
            reference.key,
            ssh_agent_signer(args.signer_socket, intent.author),
            expected=reference.intent_digest,
        )
        return _published_receipt(store, signed, args.offer, compact=args.compact)


def _receive(
    store: ReferenceWorkflowStore, args: argparse.Namespace
) -> dict[str, object]:
    if args.trust is not None:
        if (
            args.history
            or args.incremental
            or any(
                pin is not None
                for pin in (args.root, args.record, args.epoch, args.policy)
            )
        ):
            raise ValueError(
                "use --trust by itself for invitation pins and history mode"
            )
        pins = args.trust
        require(
            pins.repository == args.repository,
            Code.INTEGRITY,
            "trust reference is for another repository",
        )
        args.history = args.incremental = True
        args.root, args.record, args.epoch, args.policy = (
            pins.root,
            pins.record,
            pins.epoch,
            pins.policy,
        )
    online = args.source.startswith("https://")
    if not online and ("://" in args.source or args.ca_file is not None):
        raise ValueError("use an HTTPS URL for network receipt")
    if online and args.record is None:
        raise ValueError("HTTPS receipt requires --record")
    if args.incremental and not args.history:
        raise ValueError("incremental transfer requires --history")
    if args.policy is not None and not args.incremental:
        raise ValueError("--policy requires incremental history")
    progress = TransferProgress(online=online) if args.progress else None
    if args.history:
        if args.root is None or args.epoch is None or args.record is None:
            raise ValueError("accepted history requires --root, --epoch and --record")
        if progress is not None:
            progress.phase("Reading and verifying signed history.")
        if args.incremental:
            with open_incremental(args.source, ca_file=args.ca_file) as (header, fetch):
                status = store.receive_incremental(
                    header,
                    fetch,
                    root=args.root,
                    record=args.record,
                    epoch=args.epoch,
                    policy=args.policy,
                    on_object=None if progress is None else progress.object_verified,
                )
            if progress is not None:
                progress.objects()
        else:
            history = (
                fetch_artifact(args.source, read_history_stream, ca_file=args.ca_file)
                if online
                else read_history(Path(args.source))
            )
            status = store.receive_history(
                history, root=args.root, record=args.record, epoch=args.epoch
            )
        received: dict[str, object] = {
            "status": "ReceivedHistory",
            "record": status.current.record.hex(),
            "state": status.current.state.hex(),
            "heads": [head.hex() for head in status.heads],
        }
        if args.trust is not None:
            received["offered_record"] = args.record.hex()
            received["authority_epoch"] = args.epoch.hex()
            received["policy"] = args.policy.hex()
        return received
    if args.root is not None or args.epoch is not None:
        if args.root is None or args.epoch is None or args.record is None:
            raise ValueError("bootstrap requires --root, --epoch and --record")
        if progress is not None:
            progress.phase("Reading and verifying the signed bootstrap.")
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
    if progress is not None:
        progress.phase("Reading and verifying the signed revision.")
    offer = (
        fetch_artifact(args.source, read_offer_stream, ca_file=args.ca_file)
        if online
        else read_offer(Path(args.source))
    )
    record = store.receive(offer, expected=args.record)
    return {"status": "Received", "record": record.hex()}


def _reconcile_preview(
    reader: ReferenceWorkflowReader,
    args: argparse.Namespace,
) -> dict[str, object]:
    if args.select or (args.epoch is None) != (args.author is None):
        raise ValueError(
            "reconciliation uses all known heads and signing requires both --epoch and --author"
        )
    choices = []
    for choice in args.choose:
        path, separator, value = choice.rpartition(b"=")
        if not separator:
            raise ValueError("reconciliation choices use PATH=HEAD")
        choices.append((ignore_path(path), RecordId.from_hex(value.decode("ascii"))))
    preview = reader.preview_reconciliation(tuple(choices))
    response: dict[str, object] = {
        "status": preview.result.status,
        "record": preview.status.current.record.hex(),
        "heads": [item.hex() for item in preview.status.heads],
    }
    if preview.result.reason:
        response["reason"] = preview.result.reason
    if preview.result.conflicts:
        response["conflicts"] = [
            {"path": os.fsdecode(raw), "path_hex": raw.hex()}
            for context in preview.result.conflicts
            for raw in (b"/".join(context.path),)
        ]
    if args.requested_command == "reconcile":
        response["reconciliation"] = True
        response["conflict_lines"] = [
            {"record": record.hex(), "path": os.fsdecode(b"/".join(path)), "line": line}
            for record, path, line in preview.conflict_lines
        ]
    if preview.state is not None:
        response["state"] = preview.state.hex()
        if args.epoch is not None:
            intent = ReconcileIntent(
                args.repository,
                preview.status.heads,
                preview.state,
                preview.choices,
                args.epoch,
                args.author,
            )
            if args.profile == "governed-workflow" and len(intent.heads) > 1:
                with GovernedWorkflowStore.open(args.store, args.repository) as store:
                    subject, _, context = store.reconciliation_review(intent)
                response["review_intent_hex"] = intent.signing_bytes().hex()
                response["review_request"] = subject.request.hex()
                if context is None:
                    response["status"] = "ReviewRequired"
                    return response
                response["review_context"] = context.hex()
                intent = replace(intent, review_context=context)
            response["signing_bytes_hex"] = intent.signing_bytes().hex()
    return response


def _resolution_file(path: Path) -> ComposedIntent:
    intent = ComposedIntent.decode_if_composed(_small_file(path, MAX_COMPOSED_BYTES))
    if intent is None or not intent.choices or intent.review_context is not None:
        raise ValueError("expected an unsigned proposal resolution")
    return intent


def _review(store: ReviewWorkflowStore, args: argparse.Namespace) -> dict[str, object]:
    selected = tuple(args.select or ())
    reconciliation = None
    resolution = None
    if args.resolution is not None:
        if not isinstance(store, GovernedWorkflowStore):
            raise ValueError(
                "proposal conflict review requires the governed-workflow profile"
            )
        resolution = _resolution_file(args.resolution)
        subject, roster, _ = store.resolution_review(resolution)
    elif args.reconcile is not None:
        if not isinstance(store, GovernedWorkflowStore):
            raise ValueError(
                "reconciliation review requires the governed-workflow profile"
            )
        reconciliation = ReconcileIntent.decode_if_reconcile(
            _small_file(args.reconcile, MAX_RECONCILE_BYTES)
        )
        if reconciliation is None:
            raise ValueError("expected an exact reconciliation proposal")
        subject, roster, _ = store.reconciliation_review(reconciliation)
    else:
        subject, roster = store.review_material(selected)
    statement = ReviewStatement(
        roster.identity,
        args.author,
        subject,
        args.decision,
        args.serial,
        tuple(sorted(args.parent, key=lambda option: option.raw)),
        args.clears,
    )
    wire = statement.signing_bytes()
    if args.signature is None and args.signer_socket is None:
        return {
            "status": "Prepared",
            "request": subject.request.hex(),
            "signing_bytes_hex": wire.hex(),
        }
    signature = _provider(args).sign_exact(wire)
    result = store.record_review(
        statement,
        signature,
        selected=selected if len(selected) > 1 else None,
        reconciliation=reconciliation,
        resolution=resolution,
    )
    return {"status": "Recorded", "record": result.hex()}


def run(args: argparse.Namespace) -> dict[str, object]:
    governed = args.profile == "governed-workflow"
    reviewed = governed or args.profile == "reviewed-workflow"
    if not reviewed and args.profile != "reference-workflow":
        raise ValueError(
            "workflow commands require a reference or reviewed workflow profile"
        )
    reader_type: type[ReferenceWorkflowReader]
    store_type: type[ReferenceWorkflowStore]
    if governed:
        reader_type, store_type = GovernedWorkflowReader, GovernedWorkflowStore
    elif reviewed:
        reader_type, store_type = ReviewWorkflowReader, ReviewWorkflowStore
    else:
        reader_type, store_type = ReferenceWorkflowReader, ReferenceWorkflowStore
    if args.command == "publish":
        return _publish_handoff(reader_type, store_type, args)
    if args.command == "team" and args.action in ("acknowledge", "receipts"):
        if not governed:
            raise ValueError("team membership receipts require a governed workspace")
        from . import membership_receipt_store as receipts

        with GovernedWorkflowReader.open(args.store, args.repository) as team_reader:
            if args.action == "receipts":
                policy, confirmed = receipts.membership_receipts(team_reader)
                return {
                    "status": "MembershipReceipts",
                    "epoch": policy.roster.epoch.hex(),
                    "policy": policy.identity.hex(),
                    "members": [
                        {
                            "peer": openssh_fingerprint(key),
                            "confirmed": key in confirmed,
                        }
                        for key, _ in policy.roster.devices
                    ],
                }
            membership_receipt = receipts.acknowledge(
                team_reader,
                args.trust,
                ssh_agent_signer(args.signer_socket, args.author),
            )
        raw = membership_receipt.encode()
        path = args.destination

        def write(stream: BinaryIO) -> None:
            stream.write(raw)

        def same(parent: int) -> bool:
            return (
                _small_file(
                    Path(path.name), MAX_MEMBERSHIP_RECEIPT_BYTES, parent=parent
                )
                == raw
            )

        write_checked_file(path, write, same)
        return {
            "status": "MembershipReceiptWritten",
            "epoch": membership_receipt.epoch.hex(),
            "policy": membership_receipt.policy.hex(),
            "peer": openssh_fingerprint(membership_receipt.peer),
            "file": str(path),
        }
    if args.command == "inbox":
        with reader_type.open(args.store, args.repository) as reader:
            return inbox(
                reader,
                limit=args.limit,
                after_prepared=args.after_prepared,
                after_proposal=args.after_proposal,
            )
    if args.command == "catch-up" and args.record is None:
        with reader_type.open(args.store, args.repository) as reader:
            peer = reader.peer_status()
        status: dict[str, object] = {
            "record": peer.current.record.hex(),
            "state": peer.current.state.hex(),
        }
        if len(peer.heads) > 1:
            status["status"] = "ChoiceRequired"
            status["heads"] = [head.hex() for head in peer.heads]
        elif peer.heads == (peer.current.record,):
            status["status"] = "UpToDate"
        else:
            status["status"] = "CatchUpAvailable"
            status["target"] = peer.heads[0].hex()
        return status
    if args.command == "workflow-status":
        resolution = None
        if args.requested_command == "preview":
            if args.resolution is not None:
                if not governed:
                    raise ValueError(
                        "proposal conflict resolution requires the governed-workflow profile"
                    )
                if (
                    args.select
                    or args.author
                    or args.choose
                    or args.write_proposal
                    or args.published
                ):
                    raise ValueError(
                        "--resolution supplies the revisions, choices and author"
                    )
                resolution = _resolution_file(args.resolution)
                args.select = resolution.selected
            elif not args.select:
                raise ValueError(
                    "preview requires exact revision IDs or --resolution FILE"
                )
        if args.requested_command == "preview" and args.published:
            if (
                len(args.select) != 1
                or args.author is not None
                or args.write_intent is not None
                or args.choose
                or args.write_proposal is not None
            ):
                raise ValueError(
                    "--published needs one revision and takes no signing options"
                )
            with reader_type.open(args.store, args.repository) as reader:
                candidate = reader.published_revision(args.select[0])
                publication = candidate.intent
                revision_hex = candidate.identity.hex()
                published_reply: dict[str, object] = {
                    "status": "PublishedRevision",
                    "parent": publication.basis.record.hex(),
                    "parent_state": publication.basis.state.hex(),
                    "selected": [revision_hex],
                    "state": publication.state.hex(),
                    "comparison": compare_observed_states(
                        reader,
                        publication.basis.state,
                        publication.state,
                        None,
                        args.limit,
                        args.after_path_hex,
                    ),
                }
                if not args.json:
                    published_reply["signing_fingerprints"] = {
                        revision_hex: openssh_fingerprint(publication.author)
                    }
                return published_reply
        if (
            args.requested_command in ("preview", "reconcile")
            and args.author is not None
        ):
            with store_type.open(args.store, args.repository) as store:
                heads = store._trust().bundle.heads
                require(
                    len(heads) == 1,
                    Code.INTEGRITY,
                    "preview needs one pinned authority epoch",
                )
                args.epoch = heads[0]
        if resolution is not None:
            args.author, args.epoch = resolution.author, resolution.epoch
        if args.write_intent is not None and (
            args.epoch is None or args.author is None
        ):
            raise ValueError(
                "--write-intent requires a signing author and authority epoch"
            )
        if args.write_proposal is not None and not (
            governed
            and (
                args.reconcile or (args.requested_command == "preview" and args.choose)
            )
            and args.epoch is not None
            and args.author is not None
        ):
            raise ValueError(
                "--write-proposal requires a governed reconciliation or proposal resolution with an author and epoch"
            )
        if args.write_proposal is not None and args.write_intent is not None:
            raise ValueError(
                "export a proposal or an acceptance intent in a single preview"
            )
        with reader_type.open(args.store, args.repository) as reader:
            if args.reconcile:
                return _export_preview(args, _reconcile_preview(reader, args))
            if args.choose and args.requested_command != "preview":
                raise ValueError("status --choose requires --reconcile")
            if args.select:
                if (args.epoch is None) != (args.author is None):
                    raise ValueError("signing requires both --epoch and --author")
                requested_choices = []
                for choice in args.choose:
                    path, separator, value = choice.rpartition(b"=")
                    if not separator:
                        raise ValueError("proposal choices use PATH=RECORD")
                    requested_choices.append(
                        (ignore_path(path), RecordId.from_hex(value.decode("ascii")))
                    )
                preview, objects = reader.preview_selection_objects(
                    tuple(args.select),
                    choices=tuple(requested_choices)
                    if resolution is None
                    else resolution.choice_requests(),
                )
                if (
                    governed
                    and args.requested_command == "preview"
                    and preview.normalized.status != "Ready"
                    and (integrations := known_integrations(reader, preview.selected))
                ):
                    return {
                        "status": "AlreadyAccepted",
                        "parent": preview.parent.record.hex(),
                        "selected": [identity.hex() for identity in preview.selected],
                        "accepted_in": integrations,
                    }
                if resolution is not None:
                    require(
                        preview.parent == resolution.parent
                        and preview.state == resolution.result
                        and preview.choices == resolution.choices,
                        Code.INTEGRITY,
                        "saved resolution differs from the current exact selection",
                    )
                reply: dict[str, object] = {
                    "status": preview.normalized.status,
                    "parent": preview.parent.record.hex(),
                    "parent_state": preview.parent.state.hex(),
                    "selected": [identity.hex() for identity in preview.selected],
                }
                if (
                    args.requested_command == "preview"
                    and governed
                    and preview.normalized.status == "Conflicted"
                ):
                    reply["resolution_available"] = True
                if preview.choices:
                    reply["resolution_choices"] = [
                        {
                            "path": os.fsdecode(raw),
                            "path_hex": raw.hex(),
                            "record": choice.record.hex(),
                        }
                        for choice in preview.choices
                        for raw in (b"/".join(choice.path),)
                    ]
                if args.requested_command == "preview" and not args.json:
                    reply["signing_fingerprints"] = {
                        record.hex(): openssh_fingerprint(key)
                        for record, key in preview.signing_keys
                    }
                if args.requested_command == "preview" and preview.conflict_lines:
                    reply["conflict_lines"] = [
                        {
                            "record": record.hex(),
                            "path": os.fsdecode(raw),
                            "path_hex": raw.hex(),
                            "line": line,
                        }
                        for record, path, line in preview.conflict_lines
                        for raw in (b"/".join(path),)
                    ]
                if preview.normalized.reason:
                    reply["reason"] = preview.normalized.reason
                if preview.normalized.conflicts:
                    reply["conflicts"] = [
                        [part.hex() for part in conflict.path]
                        for conflict in preview.normalized.conflicts
                    ]
                    if args.requested_command == "preview":
                        related = []
                        for conflict in preview.normalized.conflicts:
                            sources = dict(conflict.sources)
                            parent_view = sources.get(preview.parent.record)
                            related.append(
                                [
                                    record.hex()
                                    for record in preview.selected
                                    if parent_view is not None
                                    and record in sources
                                    and sources[record] != parent_view
                                ]
                            )
                        reply["conflict_sources"] = related
                budget = preview.normalized.budget
                if (
                    args.requested_command == "preview"
                    and budget is not None
                    and budget.path is not None
                ):
                    reply["merge_limit"] = {
                        "dimension": budget.dimension,
                        "limit": budget.limit,
                        "observed": budget.observed,
                        "path_hex": [p.hex() for p in budget.path],
                    }
                if preview.state is not None:
                    reply["state"] = preview.state.hex()
                    reply["changes"] = [
                        {"path": os.fsdecode(raw), "path_hex": raw.hex()}
                        for path in preview.changes
                        for raw in (b"/".join(path),)
                    ]
                    if args.requested_command == "preview":
                        reply["comparison"] = compare_observed_states(
                            reader,
                            preview.parent.state,
                            preview.state,
                            objects.get,
                            args.limit,
                            args.after_path_hex,
                        )
                    context = None
                    if preview.choices:
                        if args.author is None:
                            reply["review_status"] = "ReviewRequired"
                            return reply
                        resolved_intent = resolution or ComposedIntent(
                            preview.parent,
                            preview.selected,
                            preview.state,
                            args.epoch,
                            args.author,
                            choices=preview.choices,
                        )
                        with GovernedWorkflowStore.open(
                            args.store, args.repository
                        ) as store:
                            subject, _, context = store.resolution_review(
                                resolved_intent
                            )
                        reply["review_intent_hex"] = (
                            resolved_intent.signing_bytes().hex()
                        )
                        reply["review_request"] = subject.request.hex()
                        if context is None:
                            reply["review_status"] = "ReviewRequired"
                            if resolution is None or args.write_intent is not None:
                                reply["status"] = "ReviewRequired"
                        else:
                            reply["review_context"] = context.hex()
                            reply["signing_bytes_hex"] = (
                                replace(resolved_intent, review_context=context)
                                .signing_bytes()
                                .hex()
                            )
                        return _export_preview(args, reply)
                    if reviewed:
                        with store_type.open(args.store, args.repository) as store:
                            assert isinstance(store, ReviewWorkflowStore)
                            check = (
                                store.eligible_review_context
                                if args.requested_command == "preview"
                                else store.acceptance_review_context
                            )
                            try:
                                subject, context = check(
                                    preview.selected, expected_parent=preview.parent
                                )
                            except InactiveReviewAuthor:
                                if args.requested_command != "preview":
                                    raise
                                reply["status"] = "ChoiceRequired"
                                reply["reason"] = (
                                    "A selected author is absent from the current review roster. "
                                    "Choose other revisions or ask a current publisher to share a fresh revision."
                                )
                                return reply
                        reply["review_request"] = subject.request.hex()
                        if context is None:
                            reply["review_status"] = "ReviewRequired"
                            reply["reason"] = (
                                "The review policy still needs an eligible decision for this selection."
                            )
                            if args.author is not None:
                                reply["status"] = "ReviewRequired"
                            return reply
                        reply["review_context"] = context.hex()
                    if args.epoch is not None:
                        intent: AcceptanceIntent | ComposedIntent
                        if len(preview.selected) == 1:
                            intent = AcceptanceIntent(
                                preview.parent,
                                preview.selected[0],
                                preview.state,
                                args.epoch,
                                args.author,
                                context,
                            )
                        else:
                            intent = ComposedIntent(
                                preview.parent,
                                preview.selected,
                                preview.state,
                                args.epoch,
                                args.author,
                                context,
                            )
                        reply["signing_bytes_hex"] = intent.signing_bytes().hex()
                return _export_preview(args, reply)
            if args.epoch is not None or args.author is not None:
                raise ValueError("signing requires --select")
            peers = reader.peer_status()
            basis = peers.current
            if peers.heads != (basis.record,):
                return {
                    "status": "Diverged" if len(peers.heads) > 1 else "Behind",
                    "record": basis.record.hex(),
                    "state": basis.state.hex(),
                    "heads": [head.hex() for head in peers.heads],
                }
        return {
            "status": "Accepted",
            "record": basis.record.hex(),
            "state": basis.state.hex(),
        }
    with store_type.open(args.store, args.repository) as store:
        if args.command == "catch-up":
            basis, advanced = store.catch_up(
                args.record, ssh_agent_signer(args.signer_socket, args.author)
            )
            return {
                "status": "CaughtUp" if advanced else "UpToDate",
                "record": basis.record.hex(),
                "state": basis.state.hex(),
            }
        if args.command == "team":
            if not isinstance(store, GovernedWorkflowStore):
                raise ValueError("team requires a governed workspace")
            if args.action == "record-receipt":
                from . import membership_receipt_store as receipts

                membership_receipt, current, recorded = receipts.record_receipt(
                    store, _small_file(args.source, MAX_MEMBERSHIP_RECEIPT_BYTES)
                )
                return {
                    "status": "MembershipReceiptRecorded"
                    if recorded
                    else "MembershipReceiptUnchanged",
                    "epoch": membership_receipt.epoch.hex(),
                    "policy": membership_receipt.policy.hex(),
                    "peer": openssh_fingerprint(membership_receipt.peer),
                    "current": current,
                }
            if args.action != "init":
                root = store._trust().bundle.trusted_root
                signer = ssh_agent_signer(args.signer_socket, root)
                if args.action == "replace-reviewer":
                    policy, changed = store.replace_reviewer(args.old, args.new, signer)
                    return {
                        "status": "ReviewerReplaced"
                        if changed
                        else "ReviewerUnchanged",
                        "reviewer": openssh_fingerprint(args.new),
                        "epoch": policy.roster.epoch.hex(),
                        "policy": policy.identity.hex(),
                    }
                add = args.action == "add"
                policy, changed = store.change_publisher(
                    args.publisher, signer, add=add
                )
                return {
                    "status": ("PublisherAdded" if add else "PublisherRevoked")
                    if changed
                    else "PublisherUnchanged",
                    "authorized": add,
                    "publisher": openssh_fingerprint(args.publisher),
                    "epoch": policy.roster.epoch.hex(),
                    "policy": policy.identity.hex(),
                }
            root = args.root or args.reviewer[0]
            basis, policy = store.initialize_team(
                tuple(args.publisher),
                tuple(args.reviewer),
                ssh_agent_signer(args.signer_socket, root),
            )
            return {
                "status": "TeamReady",
                "record": basis.record.hex(),
                "state": basis.state.hex(),
                "root": root.hex(),
                "epoch": policy.roster.epoch.hex(),
                "policy": policy.identity.hex(),
            }
        if args.command in ("workflow-policy", "workflow-review"):
            if not isinstance(store, ReviewWorkflowStore):
                raise ValueError(
                    "review commands require a reviewed or governed workflow profile"
                )
            if args.command == "workflow-review":
                return _review(store, args)
            policy = RequiredReview.parse(_small_file(args.source, 65536))
            if args.signer_socket is None:
                record = store.set_review_policy(
                    policy, _small_file(args.signature, 64)
                )
            else:
                root = store._trust().bundle.trusted_root
                record = store.sign_review_policy(
                    policy, ssh_agent_signer(args.signer_socket, root)
                )
            return {"status": "Pinned", "record": record.hex()}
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
        if args.command == "share":
            if args.compact and args.offer is None:
                raise ValueError("--compact requires --offer FILE")
            if not args.paths and not args.delete:
                raise ValueError(
                    "share needs at least one selected path or explicit deletion"
                )
            if args.prepare and args.offer is not None:
                raise ValueError("write the offer when signing with publish")
            source = args.save
            if isinstance(source, SaveReference):
                require(
                    source.capture.workspace == args.space,
                    Code.INVALID_CONTENT,
                    "exact Save belongs to another Space. Use its checkout or pass --space.",
                )
                verify_retained_reference(store._metadata, source)
                capture = source.capture
            else:
                capture = CaptureId(args.space, source)
            choices = tuple(
                Selection(ignore_path(path)) for path in args.paths
            ) + tuple(Selection(ignore_path(path), delete=True) for path in args.delete)
            prepared = store.reserve_share(capture, args.key, choices, args.author)
            if args.prepare:
                reference = PublicationReference(
                    args.repository,
                    args.space,
                    args.key,
                    publication_digest(prepared.signing_bytes()),
                )
                return {
                    "status": "PublicationPrepared",
                    "publication_reference": str(reference),
                }
            candidate = store.publish(
                args.space, args.key, ssh_agent_signer(args.signer_socket, args.author)
            )
            return _published_receipt(
                store, candidate, args.offer, compact=args.compact
            )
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
            if args.record is None:
                try:
                    args.record = store.accepted().record
                except ContentError as exc:
                    if (
                        args.requested_command == "invite"
                        and exc.code == Code.UNAVAILABLE
                    ):
                        raise ContentError(
                            exc.code,
                            "no accepted branch to invite from; see team init --help",
                        ) from exc
                    raise
            if args.incremental and not args.history:
                raise ValueError("incremental transfer requires --history")
            if args.bootstrap or args.history:
                if args.author is None or args.signer_socket is None:
                    raise ValueError(
                        "bootstrap and history offers require --author and --signer-socket"
                    )
                signer = ssh_agent_signer(args.signer_socket, args.author)
                if args.history:
                    if args.incremental:
                        checkpoint = write_incremental(
                            args.destination, store, args.record, signer
                        )
                        if checkpoint.policy is not None:
                            pins = CloneReference(
                                args.repository,
                                store._trust().bundle.trusted_root,
                                checkpoint.epoch,
                                checkpoint.current,
                                checkpoint.policy,
                            )
                            return {
                                "status": "Offered",
                                "record": args.record.hex(),
                                "clone_trust": str(pins),
                            }
                    else:
                        write_history(
                            args.destination, store.offer_history(args.record, signer)
                        )
                else:
                    write_bootstrap(
                        args.destination, store.offer_bootstrap(args.record, signer)
                    )
            else:
                if args.author is not None or args.signer_socket is not None:
                    raise ValueError(
                        "offer signer options require --bootstrap or --history"
                    )
                write_offer(
                    args.destination, store.offer(args.record, compact=args.compact)
                )
            return {"status": "Offered", "record": args.record.hex()}
        if args.command == "workflow-receive":
            return _receive(store, args)
        if args.command == "workflow-accept":
            raw = _small_file(args.source, MAX_RECONCILE_BYTES)
            if args.signer_socket is not None:
                parsed = (
                    ReconcileIntent.decode_if_reconcile(raw)
                    or ComposedIntent.decode_if_composed(raw)
                    or AcceptanceIntent.decode(raw)
                )
                receipt = store.accept_intent_receipt(
                    args.key,
                    parsed,
                    ssh_agent_signer(args.signer_socket, parsed.author),
                )
            else:
                if args.signature is not None:
                    raw = codec.encode([raw, _small_file(args.signature, 64)])
                signed = accepted_envelope(raw)
                receipt = store.accept_receipt(args.key, signed)
            accepted: dict[str, object] = {
                "status": "Accepted",
                "record": receipt.basis.record.hex(),
                "state": receipt.basis.state.hex(),
            }
            if args.requested_command == "accept" and not args.json:
                accepted["replayed"] = receipt.replayed
            return accepted
    raise ValueError("unknown reference workflow command")
