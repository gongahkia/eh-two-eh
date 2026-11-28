# Established peer history and reconciliation

An established-history offer carries the accepted ancestry of the
advertised heads. A checkpoint signed by a current Branch key binds the
repository, genesis record and State, selected head, complete advertised
head set, authority epoch and author. The receiving operator pins the
repository, expected selected head, root and epoch independently. Exact
dependencies follow from the retained acceptance and candidate envelopes.
Only their State closure travels. The receiver verifies signatures, exact
scopes and normalized results before publishing objects and admitting the
graph in one metadata transaction.

An empty peer selects the checkpoint's pinned head. An established peer
keeps its local selection while admitting the incoming verified history.
The known heads are maximal accepted records, including when different
records have identical State IDs. Candidate publication can continue while
heads diverge. Ordinary acceptance requires the locally selected record
to be the sole known head.

A reconciliation signs the complete locally known head set, exact
normalized State, exact conflict choices, epoch and author. A variant
choice names an input head and the digest of the rederived full path
context. Acceptance rechecks all known heads and the current authority
before advancing the local selection. A one-parent reconciliation is
available when bringing the local selection forward to the sole verified
head. It selects that existing record and retains a local signed receipt,
so peers can converge on the same identity without adding ancestry.

The artifact and reconciliation use dedicated reference domains, with
the existing path-frontiers and line-hunks profiles. Existing candidate
and acceptance identities remain unchanged. Reviewed repositories require
portable policy and decision proofs and refuse this exchange profile.
The V1 registry and existing store formats stay separate.

## CLI workflow

Use `yeokcham-v2 --profile reference-workflow --store STORE --repository REPOSITORY`
with each operation below. Sender and recipient use their own local stores
and the same independently agreed repository ID.

1. The sender runs `workflow-offer HEAD PACK --history --author KEY --signer-socket SOCKET`.
   Use the sender's selected accepted head. The sender may deliver `PACK`
   offline or serve it from a TLS endpoint controlled by the operator.
2. On a fresh recipient, run `init` and then
   `workflow-receive SOURCE --history --record HEAD --root ROOT --epoch EPOCH`.
   Use a local file or HTTPS URL for `SOURCE`. Supply `--ca-file` for a
   private certificate authority. Get the expected head, root and epoch
   independently of the pack. On an existing recipient, the same receive
   operation preserves its selection and retains the verified incoming history.
3. For a working directory, use `copy-out-plan SPACE --record RECORD --destination DEST --key checkout`
   with a fresh detached Space ID. Confirm with
   `copy-out SPACE --plan PLAN --key checkout`. Use the returned Plan ID
   and the same key. This checks out the exact accepted record into an absent
   destination. The resulting directory is detached. Repeating the plan for
   that record and Space reuses the original Save and Plan. Each Space ID binds
   to its original record. Receipt alone leaves local Spaces and files alone.
4. `workflow-status` shows `Diverged` with all known maximal heads, or
   `Behind` when the sole known head differs from the local selection. Run
   `workflow-status --reconcile` to preview an exact result. Inspect conflicting
   paths using the same copy-out flow for either head and repeat
   `--choose PATH=HEAD` for explicit path variants. Add `--epoch EPOCH --author KEY`
   to return `signing_bytes_hex` once the result is ready. Decode the hex into
   an intent file. Confirm with `workflow-accept INTENT --key KEY_FOR_THIS_REQUEST --signer-socket SOCKET`.
   The signer must have Branch and Accept permission. To recover an interrupted
   writer, replay the same receive inputs or the original intent and key.

## Profile limits

New reference stores use `attached-reference-workflow-v3`. Existing v1
and v2 reference stores can offer verified history and keep their original
format. Established-history receipt and reconciliation require v3. Clone
installs one public accepted graph with the checkpoint's authority proof.
Private Saves, pending publications outside the accepted dependency closure,
and local request receipts stay at their original peers.

An artifact is bounded by 256 control records, a 2 MiB framed header,
32,768 stored objects and 128 MiB of object data. Verification also bounds
tree walks. Divergent reconciliation uses the D4 path-frontier and line-hunk
budgets. A later milestone adds [incremental transfer, governed exchange,
and managed checkout](REFERENCE_INCREMENTAL_GOVERNED_CLONE.md) through the
same CLI. Live hosting remains separate work.

## Qualification

- Disposable Linux/Btrfs peers cloned an established v2 store containing
  direct and composed acceptance. Exact accepted ancestry and public bytes
  survived file and HTTPS delivery. A wrong head pin, a bad checkpoint signature
  and a missing dependency were refused. Private Save cursors and pending
  unselected publication were checked separately. [Peer](../../../python/tests/test_reference_peer.py) · [History](../../../python/tests/test_reference_history.py)
- Divergent fixtures covered compatible edits, a same-path conflict with an
  explicit variant choice, and distinct accepted records with identical
  States. Receiving a sibling while an offer was being signed invalidated
  that offer. A stale subset could not be accepted. Replaying an old offer
  after reconciliation kept the new selection. A further peer reproduced
  the reconciled graph and State.
- SIGKILL before and after the history receipt and reconciliation commits
  preserved either the previous state or the complete result. At checkout,
  separate cuts covered the record-to-Space binding and Save completion.
  Original-key replay recovered the exact receipts. Checkout published into
  an absent destination through the existing copy-out executor.
- A disposable OpenSSH agent signed the history offers and reconciliation
  with a separately unlocked key. The workflow checked out both peers'
  selected edits and replayed acceptance after the signer exited. A separate
  10,001-entry linear fixture exercised clone, explicit selection and identical
  re-export. It used repeated content and did not exercise large divergent
  normalization. Local probe outputs are under `/home/gongahkia/yc42`.

The final regression audit matched all 1,377 collected Python cases to
eight receipts, with no failures, skips or duplicates. An earlier run
started before the v3 schema changes were finished. The reference group
was rerun against the final schema and passed all 49 cases. Ruff, strict
mypy and documentation link checks passed.
