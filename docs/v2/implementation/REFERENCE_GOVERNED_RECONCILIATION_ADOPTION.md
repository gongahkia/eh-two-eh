# Governed reconciliation and directory adoption

## Reconcile governed peers

Under `--profile governed-workflow`, receive the verified history from each
peer and run `workflow-status --reconcile --epoch EPOCH --author PROPOSER`.
The preview uses every current accepted head. Add `--choose PATH=HEAD` for
each explicit conflict choice. Once the result is determined, the preview
includes `review_intent_hex` and the exact review request. Decode the hex
into a binary proposal file.

Reviewers use `workflow-review approve --reconcile PROPOSAL --author REVIEWER`
with `--signer-socket` or the existing detached-signature flow. The review
subject binds the repository, canonical head set, exact normalized
result, conflict choices and their context, and proposing author. The
governed roster excludes the proposer's principal from the approval count.
Block, clear and withdraw use the existing decision lineage rules.

Once review is eligible, the same status preview returns `signing_bytes_hex`
with the frozen review cut. Decode it into the final intent file and run
`workflow-accept INTENT --key KEY --signer-socket SOCKET`. At commit, the
writer rechecks authority, policy, review decisions, the local selection,
and all accepted heads. The accepted fact, parents, review proof and
branch move share one transaction. Retry with the original key and intent.
On exchange, another governed peer rederives the subject and verifies the
review cut and normalized State. A one-head catch-up still selects the
already reviewed record with its own local receipt.
Use [`catch-up` from a managed checkout](../CLI_WORKFLOWS.md#review-and-accept-shared-work)
when a teammate has advanced the sole accepted head.

## Adopt a directory in place

Use the peer profile `reference-workflow` or `governed-workflow` and the
existing command with the explicit adoption flag.

```text
attach SPACE --adopt --parent PARENT --leaf NAME --staging STAGING --token TOKEN --key KEY
```

Use a fresh Space, an existing directory `PARENT/NAME`, and distinct
private parent and staging directories on the qualified Linux/Btrfs
mount. The existing root must be owned by the invoking user, with owner
read, write and search permissions and write permission restricted to the
owner. Adoption preserves the root and its working entries. It captures
Save 0 using the ordinary managed Save ignore rules, including the root
`.git` omission. The `.git` directory and ignored files remain in place.

The claim binds the root's native identity, exact initial State and original
placement. Attachment writers serialize placement on the qualified `/home`
root. The adopter checks ancestors and walks descendants for foreign
metadata, including directories skipped by Save. The only publication is
an exclusive rename of the sealed `.yeokcham-v2` marker directory into the
existing root. The writer rechecks the exact captured State and durable
Save 0 before activation. `save` and `managed-register` can then use the
established attachment. The existing stable rebind enrollment API can
sample its root and marker.

Retry using the same key, token, and paths. A changed pre-activation State,
foreign marker, substituted root, or surviving unsealed stage requires
recovery. Active receipt replay verifies the root and marker and preserves
later private edits. The placement lock coordinates writers running this
protocol. Independent filesystem writers can still alter directory contents
or placement. Cross-boot recovery of a pending adoption remains unqualified.

## Qualification

- A governed peer joined two independently reviewed heads after choosing an
  exact conflicting path. Self-approval, review of a different choice, and
  a superseded cut were refused. A withdrawal during commit qualification
  made the join stale. A rollback preserved both original heads and both
  original review receipts. A fresh peer rejected a missing join proof and
  reproduced the exact join with its complete proof.
  [Governed fixture](../../../python/tests/test_governed_reconciliation.py)
- A disposable OpenSSH agent signed the governed join through the same CLI.
  The original ungoverned intent and envelope bytes matched the previous
  implementation. The protected qualification log is under `/home/gongahkia/yc44`.
- The adoption fixture sent SIGKILL after the claim, the seal, marker
  publication, and Save 0 completion. Substitute roots and intervening
  edits were preserved and refused. The original directory and file inodes
  and modes, `.git` contents, and symlink survived activation. Later edits
  survived replay. An existing Pending Save fenced adoption. Capture
  registration and stable rebind enrollment through the store API
  succeeded. [Adoption fixture](../../../python/tests/test_attachment_adoption.py)
- Competing stores attempted adoption of the same root and nested roots.
  In each race exactly one received an attachment. An existing attachment
  under a directory ignored by Save also fenced adoption of the ancestor.
- A detached copy-out of a verified governed clone was adopted through the
  CLI. Its directory inode stayed the same and Save 0 matched the signed
  accepted State. The probe receipt is under `/home/gongahkia/yc44`.

The regression audit matched all 1,386 collected Python tests to passing
receipts. The adoption fixtures were rerun separately on the final code.
Ruff, strict mypy, and documentation link checks passed.
