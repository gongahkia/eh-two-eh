# Incremental exchange and managed clone

Yeokcham uses the same `workflow-offer`, `workflow-receive`, `workflow-status`,
`workflow-accept`, and `attach` operations for interactive and scripted use.
These workflows apply to the Linux/Btrfs reference profiles. [Established history workflow](REFERENCE_ACCEPTED_HISTORY.md)

## Clone with a trust reference

When the sender runs `workflow-offer HEAD DIRECTORY --history --incremental --author KEY --signer-socket SOCKET` on a governed repository, the CLI prints a `yc2-clone` reference. Send that reference directly to the recipient through a trusted channel independent of the offer directory or HTTPS server. The recipient runs:

```sh
yeokcham-v2 clone SOURCE PROJECT --trust "$TRUST_REFERENCE"
```

The reference carries the repository ID, authority root, epoch, accepted record and policy. The receiver verifies the same five pins as the individual command-line options. Anyone can format a reference. Its provenance matters.

## Incremental history

Add `--history --incremental` to `workflow-offer HEAD DIRECTORY --author KEY --signer-socket SOCKET`.
The resulting directory contains a signed checkpoint at `history`, signed
controls under `controls/`, and State objects under `objects/`. Each member
name below those directories is the lowercase hex of its exact record or
object ID. Deliver the directory as files or serve it under an
operator-controlled HTTPS path. The source publishes the complete directory
with a no-replace rename.

Use `workflow-receive SOURCE --history --incremental --record HEAD --root ROOT --epoch EPOCH`.
`SOURCE` is the local directory or HTTPS base URL. Get the pins independently
of the source. A recipient verifies the checkpoint against those pins before
requesting controls. It starts from the signed heads and checks each dependency
in its expected role and identity before discovering the next dependencies.
Known controls are read from the recipient's verified repository and fetched
by record ID only when absent. The recipient then reads and verifies the exact
State closure, fetching missing objects by stored identity. Replay can resume
after a stopped transfer or reuse controls and objects from a previous history. Authority,
accepted metadata and the initial selection commit together after complete
verification. A stopped import can leave durable, unreferenced objects for
resume. Reclamation stays subject to the store's retention rules.

New offers use the addressed v2 framing. Existing v1 offers with inline
controls remain readable and replay with their original bytes. The checkpoint
signature covers the same closure roots in both framings. Governed policy chains
and review cuts travel in the bounded header. The addressed header uses the
`yeokcham/reference/addressed-history/v2` or
`yeokcham/reference/addressed-governed-history/v2` framing tag and an empty inline
control array. The checkpoint declares the heads. The role of each subsequent
control follows from its verified dependency edge. The recipient sends no
inventory of its repository.

The incremental format allows up to 8,192 controls, a 16 MiB header, and up
to 262,144 objects or 4 GiB of unique object bytes. Control bytes, per-object
and per-snapshot work, and aggregate verification also have limits. The
normalizer keeps its D4 limits for composed and divergent history. HTTPS uses
one request for the checkpoint and one per missing control or object. A
fresh peer verifies the complete referenced closure before it admits history.

## Governed history

Initialize fresh governed peers with `--profile governed-workflow`. Use the
ordinary `workflow-policy`, `workflow-review`, `workflow-status --select`,
and `workflow-accept` operations to configure and accept reviewed work. The
acceptance signing bytes commit to an exact review cut. Request new signing
bytes after the review decisions change. The writer evaluates the decisions
and seals the proof in the same transaction as the accepted record.

Offer under the same incremental mode. A recipient adds `--policy POLICY`
with the independently verified current policy ID. The signed checkpoint
commits to that ID. Both peers verify the root-signed policy chain, the exact
direct or composed review subject, reviewer decisions and their causal
dependencies, and the result. A recipient requires its known policy chain
to be a prefix of the received chain. An exporter can carry only the exact
review cut committed to by the acceptance signer. Independent delivery
of decisions is still necessary to detect omissions from that cut.

Governed peers can retain divergent accepted heads, and a peer that is
only behind can select the sole verified head. A later milestone adds an
exact review subject for [governed multi-head reconciliation](REFERENCE_GOVERNED_RECONCILIATION_ADOPTION.md).
Existing `reviewed-workflow` stores continue to use local review. Their historical
acceptance signatures lack a portable review-cut commitment.

## Managed checkout

With the contextual CLI, one command verifies an incremental governed
checkpoint from a directory or HTTPS URL and attaches the exact accepted
revision in an absent destination. Obtain all five pins independently.

```sh
yeokcham-v2 clone SOURCE DIRECTORY --repository-id REPO --root ROOT \
  --epoch EPOCH --record HEAD --policy POLICY
```

The clone registers the new Space for automatic Saves. Use the same
`workflow-receive --history --incremental` operation from inside the cloned
directory to receive later verified history. Review and select shared work
with the existing workflow commands.

After history receipt, use
`attach SPACE --record RECORD --parent PARENT --staging STAGING --leaf NAME --token TOKEN --key KEY`.
Supply a fresh Space ID, an absent destination leaf and distinct private
parent and staging directories. The record becomes Save 0. The writer
stages the exact State, seals its ownership, installs with no-replace and
verifies the State before activating the managed directory. The working
directory can then use `save` and opt into `managed-register`.

Retry with the same record, placement, key and token. Once activated, the
retry verifies attachment identity and preserves later working changes. An
existing destination is refused in seeded checkout. A separate explicit
mode supports [adoption of an existing directory](REFERENCE_GOVERNED_RECONCILIATION_ADOPTION.md).
If an interruption leaves an unsealed
staging directory, retry preserves it and requires Recovery. Use `copy-out`
for an ordinary detached directory.

## Qualification

- File receipt survived SIGKILL after the first durable object. The fixture
  removed that object from the offer, then retried successfully using the
  retained object. Tampered bytes were refused. HTTPS fetched each missing
  object once and fetched no object bodies on exact replay. [Incremental fixture](../../../python/tests/test_reference_incremental.py) · [HTTPS fixture](../../../python/tests/test_reference_peer.py)
- A separate round trip exchanged 264 signed controls and 1,953 objects
  totaling 138,610,976 bytes. The compact offer rejected the larger graph.
  The incremental clone selected the exact record, and replay fetched no
  objects. Source installation, export, clone and replay together took
  468.54 seconds while the regression suite was running.
- Governed direct and composed selections carried the committed approval,
  block, and clearance. The fixtures rejected a stale acceptance context,
  missing or changed evidence, and rollback of local policy. They rolled
  back an interrupted metadata transaction, cloned a fresh peer, and
  advanced an established peer to the same accepted record. [Governed fixture](../../../python/tests/test_governed_exchange.py)
- A managed checkout interrupted after native publication fenced Save until
  activation. Original-token retry verified the result and preserved private
  work written later. An occupied destination was preserved. A separate
  pre-seal interruption retained the unsealed stage and refused publication.
  [Managed checkout fixture](../../../python/tests/test_managed_checkout.py)
- A disposable OpenSSH agent signed publication, governed acceptance and
  offer through the CLI. A fresh peer received the offer and attached its
  exact accepted State. The original acceptance replayed after the signer
  exited. Local probe records are under `/home/gongahkia/yc43`.

The full Python audit matched all 1,381 collected tests to passing receipts.
One runner stopped before writing its report. The affected group was split
and rerun, and all three receipts passed. Ruff, strict mypy and documentation
links passed. The prior reference and reviewed profile markers and SQLite
DDL matched the original bytes.
