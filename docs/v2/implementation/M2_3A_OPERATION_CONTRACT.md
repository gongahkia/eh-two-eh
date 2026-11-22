# M2.3A durable operation contract

**PARTIALLY_FROZEN.** The ordered private controls and logical rules below
define the reference profile for selecting an existing Save on a qualified,
already attached Space. Same-boot and same-mount native proofs are mandatory.
The production attachment bootstrap, v2 SQL adapter, retirement handoff,
cross-boot identity recovery and physical executor remain gated. No writer
or record registry changes were made.
[M2.2 preview](M2_2_PREVIEW_REPORT.md) ·
[D3 identity and execution rules](../D3_CONTRACT_FREEZE.md) ·
[D4 ownership](../D4_BLOCKER_RESOLUTION.md)

## Private control encoding

Use the retained deterministic CBOR subset as narrowed here. One definite
array record, shortest arguments, major types 0 (unsigned integer),
2 (byte string), 4 (array), and simple null `f6` only. No text, maps,
booleans, other simple values, negative numbers, tags, indefinite values,
extensions or trailing bytes. Array arity is exact even when nullable.
The first two fields are private control tag and version 1. All other
tags, versions, modes, proof variants, and enlarged limits refuse.
Hash raw canonical bytes with SHA-256 of the stated ASCII domain, a
single NUL, and the bytes. These are typed private digests, separate from
StoredObjectId, FullContentId, SnapshotId, CaptureId and signed RecordId.
SnapshotId/TreeId/ContentId references continue to name existing exact
canonical content, tree and snapshot objects. This uses the prior PlanId
domain unchanged and allocates no public or content envelope kind.
[Retained codec](../../../python/src/yeokcham/codec.py) ·
[RFC 8949 deterministic encoding](https://www.rfc-editor.org/rfc/rfc8949.html)

Fixed-length `B16`, `B20`, and `B32` are opaque byte strings. All
unspecified numeric values are nonnegative signed-int64 integers
(`0..9223372036854775807`). Counters cannot wrap. Sequence values in this
profile end at `9223372036854775806`, the v1 last allocatable sequence.
`U32` is `0..4294967295`. `U64be` is exactly eight bytes, unsigned
big-endian, used for native mount IDs rather than crossing the retained
integer policy. `Path` is 1–64 raw byte components, 1–255 bytes each,
excluding dot, dot-dot, slash, NUL, and reserved scope. Root-absolute
locations are encoded relative to the trusted system /home mount, never
as strings with a directory traversal interpretation. Derive the private
slot parent below the held store root as
`staging/restore/<32 lowercase hex digits of OperationId>/<generation in decimal>`.
Use `0` for generation zero and omit leading zeroes otherwise. Resolve the
parent by constrained descriptors on the qualified mount and require its
identity to equal the recorded Slot parent before accessing the exact raw
leaf. A path name alone cannot identify a reopened stage.

Admit at most 8 MiB, 131,200 items and 24 container levels per control,
further capped to 8,192 paths, actions and entries per inventory and
4 MiB aggregate raw path bytes per inventory. Limits apply before
allocation, decoding and enumeration. Sorted path inventories use
lexicographic tuples of raw bytes, shorter prefix first. Action orders
are contiguous zero-indexed ordinals in sorted raw path order with
no equal or prefix-overlapping paths. Pair references in a proof are in
action ordinal order. Multi-evidence lists use strictly sorted unique
digests. No duplicate keys, paths, action ordinals or role identities.
Structural/encoding errors use InvalidEncoding, decoder/cost bounds
ResourceLimit, unsupported recognized versions or required features
UnsupportedFormat, well-formed but invalid semantic bindings InvalidContent,
missing closure Unavailable, verified-byte mismatch IntegrityFailure,
and stale/foreign admission produces Stale/IdentityMismatch respectively.
Nothing partial can serialize with a successful proof tag.

Ordered arrays, with exact order and positional nulls:

```text
Native = [0, boot_id_B16, mount_unique_U64be, dev_major_U32, dev_minor_U32,
          kind, 77, btrfs_file_handle_B20]
Binding = [path_below_home_Path, [home_native, component_native_1, ...]]
Save = [space_B16, sequence]
Expected = [workspace_version, cursor_sequence_or_null, next_sequence_or_null]
Limits = [depth, entries, path_bytes, source_bytes, object_bytes, objects]
Image = [Native, mode, exact_ref_B32]
Slot = [private_parent_Native, raw_component]
Entry = [relative_Path, Image, length_or_null, mtime_ns_or_null, ctime_ns_or_null]
Side = [0] | [1, Image] | [2]
Location = [Binding, raw_component, Native]

Plan = [0, 1, repo_B32, space_B16, kind, operation_B16, target_Save,
        target_state_B32, Expected, attachment_token_B16, Binding,
        observation_B32, baseline_state_B32, source_state_B32,
        safety_state_B32, Limits, ignore_policy, affected_Paths,
        obstructions, Actions, confirmation_nonce_B16]
Action = [1, 1, operation_B16, generation, ordinal, relative_Path,
          live_parent_Native, preimage_or_null, postimage_or_null,
          stage_Slot_or_null, retained_Slot_or_null, action_kind, flush_mask]
Observation = [2, 1, repo_B32, space_B16, Binding, observed_state_B32,
               wall_start_ns_or_null, wall_end_ns_or_null, elapsed_ns,
               ignore_policy, Limits, Entries]
Pair = [3, 1, operation_B16, generation, serial, ordinal,
        observation_B32, class, live_Side, stage_Side, retained_Side,
        observed_flush_mask, Location_or_null]
Materialized = [4, 1, operation_B16, generation, intent_digest_B32,
                first_serial, last_serial, resulting_state_B32,
                observation_B32, pair_digests_in_ordinal_order]
RecoveryIntent = [5, 1, repo_B32, space_B16, operation_B16, generation,
                  original_plan_B32, paused_serial, recovery_kind,
                  observation_B32, safety_state_B32, result_state_B32,
                  Limits, affected_Paths, Actions, evidence_digests,
                  confirmation_nonce_B16]
Confirmation = [6, 1, repo_B32, space_B16, operation_B16, generation,
                intent_digest_B32, confirmation_nonce_B16, policy]
Request = [7, 1, repo_B32, space_B16, kind, operation_B16, plan_B32]
Handoff = [8, 1, repo_B32, source_db_sha256_B32, source_Binding,
           destination_Binding, transfer_token_B16, 1, 2]
```

| Tag | Domain |
| --- | --- |
| 0 | `yeokcham/plan/v2` |
| 1 | `yeokcham/restore-action/v1` |
| 2 | `yeokcham/observation/v2` |
| 3 | `yeokcham/restore-pair/v1` |
| 4 | `yeokcham/restore-materialized/v1` |
| 5 | `yeokcham/restore-recovery/v1` |
| 6 | `yeokcham/restore-confirmation/v1` |
| 7 | `yeokcham/restore-request/v1` |
| 8 | `yeokcham/private-migration/v1` |

- `Native.kind` uses 0 regular file, 1 symlink, 2 directory. `Image.mode`
  uses 0 regular, 1 executable, 2 symlink, 3 directory. A directory
  reference is a TreeId and its membership includes the entire verified
  subtree. Other modes carry ContentId and exact useful bytes including
  symlink targets. Directory length is null. Timestamps are evidence;
  unavailable or unrepresentable values are explicitly null where allowed.
  Observation elapsed is monotonic and nonnegative. Wall readings need
  not be ordered. Observation roots, ancestors, memberships and verified
  contents need a fresh local read. Immutable proofs bind what happened
  at their interval and give no later freshness guarantee.
- Native qualifier 0 requires local x86-64 Btrfs under the trusted /home
  mount, no link or mount traversal below the trusted anchor, unprivileged
  `name_to_handle_at(O_PATH, "", AT_EMPTY_PATH)` opaque type 77/20 bytes,
  and `statx(AT_EMPTY_PATH, STATX_MNT_ID_UNIQUE)` on the same descriptor.
  Obtain boot ID as UUID bytes. Reopen via anchored names and compare
  evidence on the pinned descriptors and fresh membership. No
  `open_by_handle_at` use. Kernel handles bind Btrfs object, subvolume
  and generation. Bytes remain opaque across models. If boot, mount,
  path binding, handle availability or qualifier changes, never guess
  continuity. Pause for explicit recovery. Format 1 admits no alternate
  native form. Production acquisition, remount/reboot and inode reuse
  stress qualification remain open.
  [Handle API](https://man7.org/linux/man-pages/man2/name_to_handle_at.2.html) ·
  [statx](https://man7.org/linux/man-pages/man2/statx.2.html) ·
  [Linux Btrfs handle source](https://raw.githubusercontent.com/torvalds/linux/master/fs/btrfs/export.c)
- Restore kind 0 selects a particular existing Save of the same Space.
  Copy-out, shared acceptance and unmanaged attachment have no valid
  encoding in this profile. D4's DestinationClaim-v1 and N08–N12 are
  preserved as separate future consumer gates. OperationId and attachment
  token are distinct 16-byte random IDs allocated with OS CSPRNG. A plan
  preallocates its operation ID and never reuses it. An immutable staged
  plan is created only from a new verified executable observation,
  complete stage inventory, exact scope and root authority. A preview
  carries no plan or confirmation authority.
- Ignore policy 0 and Limits are M2.1, in the stated field order, with
  ceilings of 64, 8192, 4 MiB, 64 MiB, 80 MiB and 16384 respectively.
  Exclude root .git and refuse internal metadata, effective ignore
  rules, symbolic intermediates and unsupported/overlapping placements.
  The Plan's obstructions list must be `[]`; any blocker is reported
  separately by advisory preview. Its affected list is the exact union
  of paths changed or displaced under the nonoverlapping actions,
  including removed/converted descendants and applicable empties.
  Verify against both State closures outside SQL. The source State
  equals the fully observed State and safety State before mutation.
  Baseline State is the verified expected current Save. Opaque references
  must resolve and verify before becoming executable.
- Action kinds 0 install absent via no-replace (pre null, post and stage
  present, retained null), 1 exchange (both images present, stage and
  retained are the same private slot), and 2 move original into exclusive
  retained slot (pre present, post and stage null, retained present).
  Postimage native identity equals the staged entry exactly. The
  retained-original native identity and useful bytes are precisely the
  preimage. In generation 0 the action owner and count match its Plan.
  Future bindings must prove private slot ownership separately, including
  absence where required. Flush mask requires 3 (bit 0 live parent,
  bit 1 private affected parent), plus independently synced staged file
  bytes, modes and directory hierarchy before Prepared. Pair records
  the observed flush bits 0–3. These bits are evidence flags, never an
  assertion that fsync succeeded by themselves.
- Side tags are confirmed absent, completely verified image, and
  unknown. Pair classes are 0 exact pre-pair, 1 exact post-pair,
  2 unexpected bytes, 3 moved/substituted, 4 unsure durability/ownership.
  Per-side absence must be proved by an anchored lookup. Class 0 and
  1 forbid unknown sides and require all exact side and location
  identities from matching intent. Exact exchange post-pair requires
  the staged entry at the live name and the original at the retained
  slot. Class 3 may carry confirmed relocated evidence in Location.
  Null Location means no confirmed relocated spelling. Partial
  multi-action state is a mix of valid per-action classes; it is never
  one successful Materialized fact.
- Materialized requires generation-matching proofs for every action,
  latest accepted pair serial within the stated interval, only exact
  post-pairs with flush mask 3, full resulting target snapshot and
  unchanged qualified ancestry, and complete retained-original closure.
  Even all attempted action flags cannot substitute for these checks.
  A zero-action proof still needs a full, fresh whole-scope observation.
  SQL must verify references and counts, while the adapter independently
  verifies bytes, physical membership, post-pairs and flush results.
- Recovery generations start at 1, increase exactly once under the
  original owner, and never rewrite the Plan or phase history. Mode 0
  keep exactly observed uses no actions and result equals observed
  State. Mode 1 restore safety requires a newly confirmed action
  inventory and full preimages including unexpected work. Both require
  a complete observation and pinned evidence for displaced material,
  including changed retained nodes. Any unverified unexpected evidence
  keeps the operation Paused. A subsequent recovery may append private
  history only, with no implicit public agreement. A confirmation
  binds the exact nonce and intent digest and uses policy 0 (authorized
  explicit local confirmation). It is an assertion made by the caller's
  trusted local authority, not a signature or agent identity.
- Request keys remain 1–128 opaque bytes. Restore keys are scoped by
  (repo, Space, restore kind, key) with the Request digest above. The
  v1 private Save request digest stays `yeokcham/private-request/m1b1\0`
  with its original fields unchanged. Plan/operation/request keys each
  remain unique under their intended domain. Replays return the exact
  historical durable result even if the current cursor or tree moved.
  Same key plus different argument digest, or same plan with another key,
  refuses. A busy, lost response or uncertain COMMIT always reloads
  the original key. Native actions are classified before any retry.

## Durable state and ownership

One active operation per attached Space, including Paused, from Prepared
until Cancelled or Completed. Acquire workspace native lock, then shared
publication gate, then short SQL transaction. Readers take publication
protection first and close SQL before blocking I/O. Human waits and
confirmation hold neither writer nor root locks. External writers do
not cooperate. Application operates on bounded stage and directory fds
while the process owner is held. An immutable durable owner survives
its death. No ordinary Save in that Space during any active phase.
Other Spaces keep independent history and can read or perform work.

| Edge and authority | Native check, serial and retry rule |
| --- | --- |
| absent → Prepared | Complete objects and stage published/synced and native root/ancestry exact, safety closure and untouched work preserved. Short CAS freezes exact expected context, intent, key, pins, children and optional reservation. No ordinary mutation has occurred. Death leaves partial private stage or complete Prepared, determined by original key. |
| Prepared → Applying | Recheck exact staged target and live preimages, parent identities and confirmed authority. Advance serial once in short SQL. No native mutation before Applying commit. |
| Applying/Recovery → same phase | Durable intent exists already. Before each action prove next pre-pair or safe already-applied post-pair. Change only that bounded path via a qualified native primitive. Sync both parents, recheck full bytes and affected bindings, then acknowledge exact ordinal/proof by SQL serial CAS. Process death leaves physical classification open. Never replay a confirmed exchange. |
| Prepared/Applying/Materialized/Recovery → Paused | For stale or mismatched state, changed location, native uncertainty or incomplete verification, keep original authority, record originating phase, cause, latest known evidence and immutable pending generation. No cleanup or blind rollback. |
| Paused → recorded origin | Re-qualify exact unchanged intent and authorized classification. Compare serial, generation and expected Space. Materialized may resume metadata only. |
| Paused → Recovery | Explicit newly confirmed RecoveryIntent and durable observation/pins. Allocate a new generation under the same owner and preserve all historical controls. Physical treatment follows Applying rules except when the paused origin was Materialized. After Materialized only metadata recovery may proceed under this owner. A later physical action requires a new authorized operation after safe completion. |
| Applying/Recovery → Materialized | Full target and retained-original proof, fresh valid scope and positive sync evidence. Exact phase/serial/coverage SQL CAS with proof. After this commit no ordinary writes under that generation/intent. Later edits are later private work. |
| Materialized → Committed | In one SQL transaction recheck ownership, generation, proof, relevant context and cursor version. Publish reserved Saves as defined below, select the exact result cursor, increment version, persist original-key result. No ordinary write, replay, cleanup or new acceptance. Stale after Materialized pauses with bytes and pins intact. |
| Committed → Completed | Persist verified retention owner and transfer pins atomically with terminal progress. Return durable historical result by original key. No fresh working-tree claim or file replay. |
| Prepared → Cancelled | Confirm no ordinary mutation and preserve same safety, stage, and request/ownership facts. Mark terminal and burn any allocated sequence. Cancellation after a mutation is a pause. |

In all cases retain original and foreign/substituted names and images.
Unverifiable parent movement, fd snapshot races and unexpected bytes pause.
When stage, postimage and retained original have changed, both sides survive.
A transition serial starts at 0, increases exactly once per admitted
progress event, and refuses before overflow. Durable phase labels never
vindicate a missing or mismatched physical proof.

### Pin accounting and historical cursor

Publish an immutable Plan and plan pins together under the publication gate
before allowing confirmation to outlive the preparing process. Persistent
plan fact/pins protect staged input during the wait. Ordinary Save may then
stale the Plan. Prepared transfers or duplicates all needed Plan ownership
onto the active operation in the same commit after rechecking the cursor,
closure and exact native pre-pairs. A draft without a durable owner has no
executable authority.

Before Prepared publish verified complete target, source/safety and baseline
closure and all explicit proof/retained input references. Plan preparation
claims only private staging. A Prepared/Applying/Paused/Recovery operation
owns its exact CAS inventory and its physical stage/retained roots,
independently. Every recovery generation adds required pins while retaining
earlier generations. Materialized and Committed preserve the same set.
Completed/cancelled records keep original key, immutable plan, proofs and
result, transfer pins and the surveyed physical retention owner in the
same SQL transaction before release. M2.3B permits indefinite retained
ownership only. Terminal states never trigger history eviction, object
collection or physical stage deletion. There is no automatic reclamation.

Copy v1 cursor and version unchanged. Translate v1 exhausted
`next_seq=9223372036854775807` to null. The v2 fields separate cursor,
version and next allocation. Restore selects existing CaptureId without
creating duplicate target occurrence. At Prepared reserve the next sequence
only when the complete original observed State differs from the cursor's
State and needs its own safety Save. A confirmed recovery may reserve a
distinct recovery Save as necessary and any recovery child uses an explicit
parent. Only the owning operation/generation may complete its reservation.
Reservation and allocator advance commit together, version stays unchanged.
Aborted insertion before reservation COMMIT consumes nothing; a committed
reservation is burned even if cancelled or left incomplete. At Committed,
publish safety Save with the pre-restore cursor as parent and select the
target in the same transaction. Versions advance once. In generation zero
the selected occurrence is the existing target. In explicit keep-current
recovery the selected occurrence is the preoperation cursor when its State
equals the verified recovery State, otherwise a new reserved recovery Save.
In restore-safety recovery the selected occurrence is the verified original
safety Save, or the original preoperation cursor when its State matches that
safety image. A differing verified recovery-source State that must first be
preserved gets its own recovery reservation. Both the original safety Save
and any recovery Save parent to the preoperation cursor. This preserves them
as independent alternatives. It never asserts that one contains the other.
The attached Switched profiles enforce the original, keep-current and
restore-safety selection rules in SQL. [Keep current Switched](M2_3B16_RESTORE_KEEP_SWITCHED_REPORT.md) · [Safety Switched](M2_3B23_RESTORE_SAFETY_SWITCHED_REPORT.md)
Subsequent ordinary Save allocates independently and parents to the new
cursor, including earlier targets, preserving both alternatives. Unchanged
Save creates no occurrence. Exhaustion refuses before any destructive
mutation requiring a new Save or a version advance. Archived v1 requests
retain exact original historical results and argument digests.

### Attachment and operational limits

The future attachment lifecycle is exclusive installation of a new absent
root with a bound immutable marker, separate from observation of an arbitrary
directory. The proposed local marker is a bounded canonical locator carrying
RepoId, Space, attachment token and version. Its exact encoding/bootstrap
remains OPEN. At admission verify marker, exact SQL attachment, held root
and ancestor keys and nonoverlap with stores, private staging and other
attached Spaces, including same-device bind aliases and prefix overlap.
A native alias resolves to the existing attachment, not a fresh Space.
Foreign or unknown markers refuse. Movement or mismatched identity pauses
and requires an explicit location decision and requalification. Persistent
ordering across boot/mount changes and marker proof of exclusive root
provisioning remain separate open gates. Arbitrary existing-tree
attachment never follows from observational eligibility.

The [schema and qualification report](M2_3A_MIGRATION_QUALIFICATION.md)
gives exact modeled SQL, the proposed two-store handoff, and N01–N15 field
mapping. The historical copy-out defect remains reproduced and unfixed.
The staged/installed/retained exact symlink verification and independent
N01–N15 execution gates remain mandatory before any Python isolation
claim. No OCaml stub or byte predicate was changed.
[M2.0 diagnosis](M2_0_COPYOUT_DIAGNOSIS.md)
