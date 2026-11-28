# Incremental exchange and managed clone

Yeokcham uses the same `workflow-offer`, `workflow-receive`, `workflow-status`,
`workflow-accept`, and `attach` operations for interactive and scripted use.
These workflows apply to the Linux/Btrfs reference profiles. [Established history workflow](REFERENCE_ACCEPTED_HISTORY.md)

## Incremental history

Add `--history --incremental` to `workflow-offer HEAD DIRECTORY --author KEY --signer-socket SOCKET`.
The resulting directory contains a signed checkpoint and control header at
`history`. The objects it references are under `objects/`, named by exact
stored identity. Deliver the directory as files or serve it under an
operator-controlled HTTPS path. The source publishes the complete directory
with a no-replace rename.

Use `workflow-receive SOURCE --history --incremental --record HEAD --root ROOT --epoch EPOCH`.
`SOURCE` is the local directory or HTTPS base URL. Get the pins independently
of the source. A recipient validates the checkpoint and control dependencies
before fetching objects. It walks the exact referenced closure, verifies each
object, and reuses retained objects by identity. Replay can resume after a
stopped transfer or reuse objects from a previous history. Authority,
accepted metadata and the initial selection commit together after complete
verification. A stopped import can leave durable, unreferenced objects for
resume. Reclamation stays subject to the store's retention rules.

The incremental format allows 8,192 controls, a 16 MiB header, and up to
262,144 objects or 4 GiB of unique object bytes. Per-object, per-snapshot and
aggregate verification work have their own bounds. The normalizer keeps its
D4 limits for composed and divergent history. HTTPS uses one request per
missing object. Fresh peers still need the complete control header, and
transfer negotiation for skipping known controls remains open.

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
