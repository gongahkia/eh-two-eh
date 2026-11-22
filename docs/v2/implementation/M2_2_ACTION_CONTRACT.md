# M2.2 restore preview and native action contract

The preview contract below is scoped to M2.2. The action protocol describes
requirements for a later executor. Its durable SQL and encoding proposals
require owner review and separate implementation authorization.
[M2.1 observation](M2_1_OBSERVATION_CONTRACT.md) · [M1b recovery](M1B2_RECOVERY_CONTRACT.md)

## Preview contract

The typed entry point is
`preview_restore(store, repository, workspace, root, *, target, target_state, expected, mode, policy, limits)`.
`root` uses the M2.1 provisioned raw-byte path profile. Both target
`CaptureId` and target `SnapshotId` are explicit and must agree with the
same Space's retained row. `expected` is the full M1b cursor/version
record. The only admitted combination is in-place preview under the
`PreviewPolicy.M2_1` observation rules. Copy-out requests
return a typed refusal. There is no latest selector and neither a plan
ID nor a request key is issued.

On a previously admitted store handle, use the existing fixed publication
and metadata gates in shared read-only mode. Open SQLite using `mode=ro`
and connection-local query-only, without assuming immutability. A hot
SQLite journal that needs recovery yields `RecoveryRequired`. Normal M1b
store opening and recovery are separate and retain their existing behavior.
Read the expected cursor and exact history rows in one short SQLite read
transaction. Close it before verifying the target and baseline closures.
Verify requested immutable objects under the shared publication gate.
Release that gate before reading the ordinary source tree. Recheck the
Space expectation after comparison through the read-only boundary.
Query-time or later modifications can still make the result stale.
[SQLite read-only URI](https://sqlite.org/uri.html) · [SQLite recovery](https://sqlite.org/atomiccommit.html#hot_rollback_journals)

The bounded verifier checks the complete closure and canonical bytes,
including chunked contents. Each retained input and current comparison
uses the caller's observation depth, entry, path and object limits.
Retained resolution charges actual encoded bytes including repeated
reads per State. Source byte limits apply during native observation.
Compare verified canonical content identities and the exact supported
entry modes. A passing content proof supplies neither physical
representability nor permission to displace live data.

For a complete observation return a deterministic row per path in raw
byte tuple order. The root itself is implicit. A row carries before/after
descriptors, stable change enums, an optional containing structural row,
and the classification of included work that would be displaced. A
structural row and its descendant rows describe a complete proposed
subtree. Executable bit and content changes can appear together.
Directory removals and type conversions preserve descendant information.
Unchanged rows mean no local node change. Descendants may still differ.

A differing live entry is untracked when absent from the current Save,
uncaptured when it differs from its recorded entry, and recorded otherwise.
Untracked displacement is an obstruction. Uncaptured displacement is
reported and would require preservation before execution. A directory
prefix does not grant authority to discard an omitted or later child.
Target internal names, excluded root .git paths, unsupported lengths,
unmaterializable symlink target bytes and unsupported target ignore
configuration are explicit blockers on a complete result. Retained data
can be exact and still outside native application scope.

Current ignore scope is fixed to M2.1. Root .git is outside observation and
proposed changes. Its target use is reported as an obstruction with unknown live contents,
including descendant rows, regardless of whether the excluded path exists.
An effective, malformed or unreadable ignore file prevents a complete
live comparison. The preview returns the original typed observation
refusal. It cannot identify the individual ignored obstructions in that
condition. Live unsupported nodes, reserved metadata, missing content,
root replacement and exhausted stability retries similarly refuse. There
is no optimistic partial diff.

A result binds RepositoryId, Space and cursor/version, target Save and
State, the committed baseline State, exact current State, observed root
and checked ancestor identities, and the bounded observation interval.
It supplies no persistent attachment, Save, cursor update, filesystem
change, signed capability, executable plan or freshness claim.

## Later executor safety contract

* A new operation starts with an exact verified target and a separately
  verified safety State, immutable intent, root/parent bindings, stage and
  all closure pins. Before Prepared, stage complete target data on the
  same filesystem, regular-file contents and executable state included.
  Sync files, stage directories bottom-up and their parent. Stage
  locations must be private, exclusively made, bound by opened handles
  and protected against premature reclamation. Keep all preimages,
  intended target objects and later displaced physical nodes.
* Commit immutable intent and active Space ownership before any live
  mutation. A process lock serializes workers for that Space. A durable
  owner survives process death. Reject ordinary Save on that Space while
  it has an active ownership row, including Paused. Unrelated Spaces
  proceed. Confirmation must happen outside a SQLite write transaction.
* Path actions use anchored no-follow parent handles, exact raw names
  and typed ordinal, preimage, postimage, stage and retained slots. Absent
  creation uses no-replace. A replacement requires a qualified
  preservation-aware exchange. Deletion moves to an exclusive retained
  slot. A copy-out request installs a complete stage into an absent name
  with NOREPLACE. An existing empty directory still refuses. Linux rename
  does not compare supplied inode IDs. If an external writer substitutes
  an entry before the syscall, postchecks must retain it and pause.
  [Linux rename](https://man7.org/linux/man-pages/man2/rename.2.html)
* Independently verify complete useful bytes and modes on both installed
  and retained sides. For directory actions this covers membership and
  each descendant. Exact bytes with benign timestamp changes can qualify
  under the accepted identity rules. Same inode, length and restored
  mtime cannot stand in for bytes. A later old-descriptor write remains
  possible. Sync both changed parent directories and recheck locations
  before acknowledging progress. A flush error leaves durability
  uncertain, with all known roots and paths retained.
  [Linux fsync](https://man7.org/linux/man-pages/man2/fsync.2.html)
* Commit progress using an exact serial compare-and-swap. Physical work
  and SQLite progress are separate. On retry, fully classify live,
  stage and retained entries before each next step. A matching preimage
  permits a checked action. A matching postimage plus retained original
  permits verification, sync and progress advancement. A reconstructible
  mixed set must be classified per ordinal. A later edit, unexpected
  retained bytes, missing material, substituted name/parent, relocation
  or uncertain ownership pauses with evidence and intact bytes. Never
  re-exchange a verified postimage or restore over unexpected contents.
* Prepared -> Applying -> Materialized -> Committed -> Completed.
  Materialized seals the checked resulting State, retained proofs,
  stage/destination bindings and synced actions for that historical
  boundary. There are no further ordinary worktree writes under the
  original intent once Materialized. A late stale accepted head or other
  relevant version pauses before authoritative commit. A later external
  edit belongs to the live tree and survives metadata resumption.
* Committed associates the immutable result with the original
  repository/Space/mode/key/request digest and exact cursor or accepted
  history provenance in one transaction. Copy-out leaves the source
  cursor alone. Completed records approved retention/cleanup progress.
  Completion or response loss returns the historical result for the
  same original request. It never asserts that the live tree still
  equals the result.
* Cancellation before any proven mutation records a terminal cancel
  with pins retained as required. A cancellation after mutation pauses.
  Paused records its origin phase/serial and known locations, including
  LocationChanged or UncertainDurability. Explicit recovery is a new
  checked generation linked to the original owner and evidence, with
  its own preservation obligations and confirmation. An unknown or
  changed location cannot be adopted by a marker alone. No generic
  cleanup, blind rollback, or second JSON journal is an authority.

### Physical recovery classification

| Class | Required independent evidence | Next permissible action |
| --- | --- | --- |
| A. Original present | Bound original path and identity, exact complete O, exact T in owned stage, retained slot as expected | Revalidate and perform the next authorized action only |
| B. Target installed, original retained | Bound installed and retained identities, exact T and O respectively, expected staging-slot disposition | Recheck and sync both parents, then acknowledge that action once |
| C. Partial but reconstructible | Each ordinal proves A or B and respects the frozen action dependencies/order, with the whole safety and target closure pinned | Advance only verified applied progress or continue the first eligible checked action |
| D. Unexpected bytes | Live, staged or retained content differs from the exact intended side, including writes through old descriptors | Pause and retain every counterpart. A new confirmed recovery intent can capture the unexpected State |
| E. Relocated or substituted | Logical spelling and native binding differ, including a foreign same-content entry or copied marker | Report LocationChanged or RecoveryRequired and preserve both locations. Rebinding requires verified exact evidence and an explicit recovery decision |
| F. Durability or ownership uncertain | Unresolved syscall/flush/COMMIT result, missing proof, or unverifiable scope | Preserve roots and wait for checked same-intent recovery. Refuse a new install, overwrite, rollback or cleanup |

The exact native identity fields and stable serialization across machines or
remounts remain OPEN. The prototype reports device/inode and full byte evidence
at its observed boundary. This does not establish identity continuity across
inode reuse. A held native handle can outlive pathname movement.

## Durable ownership and migration requirements

Keep one SQLite authority. Proposal names below describe typed
relationships, not adopted production DDL or canonical encodings.

| Proposed owner | Minimum persistent facts |
| --- | --- |
| Immutable plan | Repo and Space, typed PlanId and mode, expected cursor/version and exact target Save+State, bound source/destination observation, safety State, verified dependency and retention pins, algorithm/control versions |
| Immutable operation intent | OperationId, plan/Repo/Space, typed request namespace and exact key + request digest, stage and retained-root identity plus direct-parent identity, conditional destination claim and location, owner linkage |
| Immutable action | OperationId and exact ordinal, raw relative path and parent identity, action kind, exact preimage and postimage including explicit absence, stage and retained slot bindings, mode/content/tree proof references |
| Mutable progress | One active owner per Space across Prepared/Applying/Materialized/Paused and recovery, phase and monotonically increasing serial, per-action progress or ordered-prefix evidence, paused origin and explicit cause, retained ownership |
| Immutable materialization/result | Verified action/native/flush evidence and result State at Materialized, immutable committed identity and original key association, capture or unchanged cursor association as dictated by mode |
| Recovery and pins | Immutable recovery intent generations under the original owner, captured external edits and newly pinned closures, generation-owned progress and retained roots, no pin deletion before independently verified safe handoff |

Use exact length checks, immutable intent and proof triggers, FKs with
transactional publication, unique active-owner and request associations,
phase and serial transitions and an explicit release policy.
Validate root existence/content and native bindings in the adapter.
Foreign keys cannot prove physical file identity or durable bytes.
Use the existing cooperative lock order under a reviewed migration lease.
The M1b five-table schema and its format remain untouched in M2.2.

A future migration must preserve repository identity, every existing Save
and sequence, expected-cursor identity, request key/digest/result,
snapshot identity, pin and pending-request interpretation byte for byte.
The pre-migration reader must refuse the new exact version before recovery
writes. The new reader must refuse unknown versions before opening
writable. Quiesce old handles, save an independently verified recoverable
backup, and update data and version atomically. Crash before COMMIT leaves
the old reader and old database coherent. After COMMIT interruption,
recover using a version-matched reader. A marker/version mismatch needs
explicit refusal and recovery. Rollback of code alone cannot revert
physical action, discard retention, or select an unsupported old reader.
Keep existing IDs for historical records and explicitly qualify the new
operation key namespace and digest, including same-key disagreement.

**OPEN for M2.3.** M1b currently ties version, next sequence and latest
cursor together. Historical selection (earlier cursor and subsequent
branching) requires reviewed decoupling and history verification. A
restore-as-new-Save would be a distinct product choice. No production
migration DDL, canonical observation/plan/action/recovery bytes or vectors,
pin-release rules, exact readiness evidence encoding, destination
claim migration, or crash-safe rollout is approved here. A subsequent
proposal must use D4’s exact DestinationClaim-v1 candidate fields and
qualify its bounded canonical bytes and ownership checks, including a
permanent attachment for the separately managed-workspace case. The narrow
logical protocol may be reviewed independently of these open consumers.
[D3 identity and qualification gaps](../D3_CONTRACT_FREEZE.md) ·
[D4 destination and recovery](../D4_BLOCKER_RESOLUTION.md) ·
[M0 N01–N15](../m0/M0_SAFETY_AND_TRANCHE_GATES.md)

BASELINE-COPYOUT-20261116 remains unfixed. The Python isolation path must
independently qualify exact symlink bytes, installs and mismatches,
including N01–N15, before promotion. [M2.0 diagnosis](M2_0_COPYOUT_DIAGNOSIS.md)
