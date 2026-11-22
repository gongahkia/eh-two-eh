# M2.3A.1 ownership and admission contract

| Gate | Verdict |
| --- | --- |
| PRIVATE_CONTROL_ADMISSION | PARTIALLY_FROZEN |
| FRESH_V2_SCHEMA | QUALIFIED_FOR_IMPLEMENTATION for the detached profile below |
| ROOT_ATTACHMENT | PARTIAL |
| V1_TO_V2_MIGRATION | BLOCKED |
| M2_3B_FRESH_V2_READINESS | PARTIALLY_READY. The detached profile can be separately authorized. |
| M2_3B_MIGRATION_READINESS | BLOCKED |

Use a fresh, isolated v2 database for exact private history, detached
restore drafts and read-only inspection. The detached profile cannot store an
executable Plan, acknowledge a filesystem action, or claim an attachment.
It has no route from a draft to Prepared. A bound-operation store consumes
additional admission and schema rules and needs another qualification gate.
The evidence and reproduction commands are in the companion report.
[M2.3A.1 qualification](M2_3A1_QUALIFICATION.md) ·
[Prior operation contract](M2_3A_OPERATION_CONTRACT.md) ·
[Prior migration qualification](M2_3A_MIGRATION_QUALIFICATION.md)

## Fresh store admission

- Create a new owner-controlled directory in the existing qualified
  Linux x86-64 Btrfs runtime. Reuse the exact CPython/SQLite build,
  compile-options and shared-library identity checks in
  `object_files.check_runtime`. Reject active v1 and OCaml store
  namespaces and overlapping store/stage/capture roots. Existing,
  foreign and partially initialized locations are inspection/refusal cases.
- Hold descriptors to the freshly created root, lock area and private CAS.
  Create the SQLite DB and lock files with mode 0600. Create lock directories
  and objects at 0700. Set application ID `0x594b5031`, user_version 2,
  and repository profile `detached-v1`. Use STRICT tables, foreign keys,
  recursive triggers, autocommit with explicit SQL transactions, DELETE
  journaling and synchronous EXTRA on every writer connection.
  Recursive triggers are required to enforce immutable rows even through
  `INSERT OR REPLACE`. Schema admission uses the complete
  `sqlite_schema` definition allowlist, including triggers/indexes.
- In one SQLite transaction install the schema and immutable repository
  identity. Sync the closed database, objects and locks directories,
  store directory and its parent. Publish FORMAT last using exclusive
  creation, mode 0400, sync its exact bytes and both parent directories.
  Byte string is `b"YEOKCHAM-PY-PRIVATE\n2\n" + repo.hex().encode("ascii") + b"\n"`.
  A missing or inconsistent marker after interruption refuses startup,
  preserves bytes and confers no writable role. Binding requires matching
  FORMAT, app ID, version, profile, schema, exact repo and directory/file
  identity. No auto-import or write opening a v1 DB.
- Use short transactions. Writer order is Space lock, shared publication
  gate, metadata-access lease, SQLite transaction. CAS content validation,
  writes and directory sync finish before starting the Save transaction.
  No native scans, locks held across human waits, or network operations.
  Admission reuses the descriptor and lease rules of M1b, including
  checking a raw database header only while holding an exclusive metadata
  lease and no local SQLite connection. SQLite manages rollback-journal
  recovery for a validated writer. A query-only inspector refuses any
  journal/WAL/SHM sidecar and preserves all bytes. Reader always requires
  exact v2 profile before interpreting rows, uses mode=ro without
  `immutable=1` and reports typed unavailability, staleness or integrity
  failure. A new writer must requalify actual init/windows and hot-journal
  admission before promotion.
- The threat boundary is owner-controlled store files and cooperative
  clients obeying the lease protocol. Direct same-user writes can
  invalidate authority. SQLite constraints check relationships. The
  adapter checks the canonical projection and whole CAS closure. Neither
  a file mode nor a proof-shaped BLOB authenticates a filesystem result.
[M1b.1 storage authority](M1B1_STORAGE_CONTRACT.md) ·
[M1b.2 recovery](M1B2_RECOVERY_CONTRACT.md) ·
[Runtime guard](../../../python/src/yeokcham/object_files.py) ·
[SQLite read-only URI](https://www.sqlite.org/uri.html)

## Exact detached schema and request behavior

The executable reference DDL is the complete proposed table, key, check
and trigger inventory for the *detached* profile. Extra schema objects
refuse. There is no placeholder table for unqualified active-operation
facts. All numeric values use signed SQLite INTEGER; identities are
fixed-size BLOBs of the sizes enforced by the DDL or composite target
keys. Typed input validates size, path/canonical rules and exact binding
again before SQL. Ordinary writes enter through the transaction owner
listed below. SQL rejects unsupported facts through constraints or
absence of storage and a typed API must refuse explicitly.
[Fresh reference DDL](../../../python/tests/native_qualification/fresh_v2_reference.sql)

| Rows | Ownership and guard |
| --- | --- |
| repository | Init only. Immutable singleton, exact 32-byte RepoId, exact profile. |
| space | Register idempotently by 16-byte SpaceId. Starts at version 0, null cursor, allocator 0. Update only through the exact Save transition; direct cursor selection/deletion refuses. Cursor FK is deferred and exact to the same Space. version, cursor and next_seq are separate fields. |
| save_request | Transactional attempted key of 1–128 raw bytes under owning Space. A changed request owns one allocated result, protected by the unique partial index on changed result sequence. An unchanged request needs the selected same-State Save and leaves version/sequence unchanged. Existing M1b.1 digest stays SHA-256 of ASCII `yeokcham/private-request/m1b1`, NUL, canonical `[1, SpaceId, expected_version, parent_or_null, SnapshotId]`. On replay compare the original digest before stale-cursor checks; same key/different digest is RequestMismatch. The result is historical. |
| save | Immutable occurrence PK `(space,seq)`, unique `(space,key)`, exact same-Space parent and request. Occurrence creation, request result and cursor advance commit in one short SQL transaction. The FK from request to result prevents an orphan changed request at COMMIT. The Save root is the exact SnapshotId, fully verified and synced before COMMIT. No release. |
| restore_draft | Immutable diagnostic fact, unique by `(space,key)` and DraftId. Same-Space FK on each exact Save/State pair. The insertion checks the expected version, cursor and next allocator against one Space. On replay the exact Draft ID returns the original row/current disposition even after staleness; different ID under the same key refuses. Reusing the same ID with another key also refuses. Source and target closure must be available. |
| draft_close | An optional immutable disposition proves the matching draft was explicitly closed. Inserting it changes only this table. It reserves no sequence, transfers no owners, creates no Save and has no native side effect. A closed draft and both underlying Saves remain inspectable. |

The Save limit is sequence 9223372036854775806. Null `next_seq` is exhausted,
never reset. A version at signed-int64 max refuses further advancement.
The detached profile implements neither navigation nor reservation.
Historical Saves remain accessible and can be named by a draft; a
Prepared operation cannot advance the cursor because the profile cannot
represent Prepared. The future bound profile selects an existing Save
only at Committed. Subsequent ordinary Save allocates a new occurrence
parented to that selected Save, keeping the later alternative. Reserve
only when needed for a safety/recovery Save, advance the allocator
atomically, retain canceled committed reservations as permanently burned
and publish reserved occurrences only with the owning exact result.
[Prior cursor and reservation rules](M2_3A_OPERATION_CONTRACT.md#pin-accounting-and-historical-cursor)

After a process exits before COMMIT, previously committed history remains
authoritative. Unreferenced staged CAS bytes are retained, confer no Save and
are not collected. After a lost response inspect the old key and return its
exact result, or retry that same request after verified absence. No draft or
Save operation ever opens or changes a working directory. At reader admission,
validate content IDs, request digest and row correspondence and report
missing roots without treating them as empty. Use bounded/paginated row
inspection and retained content budgets. A well-formed request row cannot
substitute for a fully verified closure. The reference harness uses small
disposable data and demonstrates these edges, with adapter IO/fault tests
still required in M2.3B.

### New diagnostic control and reader outcomes

A Draft is a distinct private type with ordered deterministic CBOR:
`[9,1,RepoId_B32,SpaceId_B16,expected_version,source_seq,expected_next_or_null,source_SnapshotId_B32,target_seq,target_SnapshotId_B32]`.
Source and target are existing Saves of the same Space. Expected version is
0 through signed-int64 max. Both sequences and nonnull expected allocator
are bounded to the Save maximum. The only null is the exhausted allocator.
Cap input at 192 bytes, 14 items and depth 2 before decode. Admit exact arity
and minimal unsigned integers and byte strings. Unknown tag/version refuse
UnsupportedFormat; malformed or noncanonical bytes InvalidEncoding;
out-of-range fields/scope InvalidContent or IdentityMismatch; exact changed
Space observation Stale. Re-encode and compare raw bytes and recompute the
exact projection in SQL. DraftId is SHA-256 of
`yeokcham/restore-draft/v1`, NUL and raw canonical bytes. It is distinct
from `PlanId` and cannot be passed to the native-authority API. No operation
ID, root, physical evidence, action, confirmation, or pending-operation
phase can appear in this record.

A version-matched reader returns `DetachedDraft` with original key/intent,
same-Space historical Save facts, and disposition open/closed or stale
against the requested current Space, plus verified CAS availability.
Never infer a filesystem action from a draft. No operation can become
recovery-ready under the detached profile. An import/v1 marker is
`UnsupportedFormat`. Missing/unknown/corrupt DB facts are `InvalidStore`
or `RecoveryRequired` when admission cannot decide a pending journal.
For future bound profiles, return `RecoveryRequired` with historic operation,
original request, serial/generation, phase and retained owner references
when native attachment becomes unverifiable. Historical native bytes
remain opaque and unchanged across boot or mount changes.

## Bound-operation extension and ownership gate

M2.3A's retained private wire contract is additive to the detached profile.
All nine controls retain their original domains, tag and version, array
arity, bounds and literal vectors. The new structural checks cover nested
native identities, paths, IDs and kind-specific arity/null/side rules.
Digest agreement is encoding evidence. Only a correctly qualified
adapter may bind bytes to actual native membership, content, flush,
local authority and the exact current SQL operation. Detached readers
cannot admit these controls as executable records.
[M2.3A control grammar](M2_3A_OPERATION_CONTRACT.md#private-control-encoding) ·
[Structural and synthetic edge probe](../../../python/tests/native_qualification/ownership_control_probe.py)

One clarification preserves the existing exchange vector. A single exchange
slot serves two projected roles. Before exchange it has the staged entry
and no retained role. After exchange it has the preimage as retained
original and no remaining stage role. The absent projected side in that
case does not attest that the shared pathname is absent. Verify the one
real slot through its native identity and bytes and check role exclusivity.
A truly absent independent path still requires anchored absence evidence.
A different actual occupant pauses. See the prior Pair exact pre/post
requirement. No digest or progress flag creates Materialized.

Before an *attached* schema can be admitted, require the following
complete authority associations in a separate exact schema and profile.
They extend the prior proposal and remain open for enforceable DDL,
adapter checks and physical fault qualification.

| Family | Exact relation and transition rule for the bound profile |
| --- | --- |
| attachment | Immutable `(space,token_B16)` intent, native root and ancestor chain, exact raw path locator, stage identity and State. Exactly one admitted owner for each Space and qualified native root. Durable pending attachment, confirmed progress and retirement are separate monotone events; unresolved/retired claims and their roots remain inspectable. Physical overlap checks remain mandatory in addition to SQL uniqueness. |
| plan and action | Immutable canonical Plan BLOB + PlanId, exact `(RepoId,SpaceId,attachment token,target sequence,state,current cursor/version/allocator)`. Unique preallocated OperationId and exact mandatory action PK `(operation,generation,ordinal)`. Composite FKs bind normalized action rows to same owner and exact intent bytes. Contiguous ordinal projection and expected full affected path closure established before Prepared. Reject duplicated paths, actions and ownership. |
| request, operation and progress | Unique `(Space,operation kind,key)` + original request digest, one operation per plan and one active partial-unique owner per Space including Paused through Committed. No normal Save while any active owner exists. Append immutable progress `(op,serial)` with CAS exact predecessor, phase and generation. Recovery generation is original +1 under same original owner and requires separate immutable confirmation for the exact RecoveryIntent. Never switch the underlying root or plan by retry. |
| observations, confirmations, pairs and materialization | Immutable typed BLOBs with same-Space and same-generation composite scope. Pair references one admitted action and proof serial with exact underlying observation. Materialized consumes a complete ordinal projection of verified post-pairs, complete installed and retained-original closure, and admitted evidence. Cannot be forged by a valid BLOB or arbitrary count. Native re-read and durability checks must precede typed submission. |
| reservation and result | Immutable PK `(space,seq)`, same-Space operation FK, purpose/generation uniqueness. Burn reserved sequence at allocation commit. Result references exact committed Save, CAS cursor/version and original key; all publish in one commit. No phase edge or physical success by itself moves the cursor. |
| roots and handoff | FK-owned exact logical roots and physical stage/retained evidence. Protect immutable plan facts and all generations. A successor must own every referenced exact root/material before releasing predecessor protection in the same commit. Retain indefinitely in the initial design. SQL cannot certify physical stage safety or authorize cleanup. |

Applying, Paused, explicit Recovery, Materialized, Committed and Completed
follow the M2.3A matrix. No undo based on a phase label or a disk resemblance.
Never replay a confirmed physical action after Materialized. Paused preserves
unexpected edits, originals, verified target and the complete progress trail.
A typed reader holds no native writer lease across human review and displays
the last durable evidence as historical. Unrelated Space writers and history
readers remain independent with no repository-global cursor/generation.
[Prior state/ownership matrix](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

### Owner survival

| Phase | Surviving protection |
| --- | --- |
| Detached draft or closed draft | Source and target Save rows own their CAS snapshots and closure forever. Exact FKs prevent dangling draft references. No physical material or second pin authority. |
| Pending Plan | Immutable Plan owns exact baseline/source/safety/target CAS roots and proof references and identifies private stage material. A pending attachment has its own target and staging ownership. |
| Prepared and Applying | Original keyed operation owns the exact Plan and complete object roots and physical stage/retained slots before ordinary mutation. Canonical pinned sources remain independent from live path validity. |
| Paused and Recovery | Original owner and earlier generations remain. Add current observation, newly displaced/safety State and exact recovery resources under the new generation. Missing or changed evidence itself does not release anything. |
| Materialized and Committed | Keep all proof, stage and original owners. Atomic result commit adds committed Save roots where needed. Lost response looks up original key. |
| Completed or Cancelled | Historical Saves and retained-operation ownership survive. Retention transaction establishes any successor before transfer. Initial profile retains original physical material and references indefinitely. No automatic release or reclamation. |

## Future restricted attachment contract

Prefer absent-only installation of a complete empty ordinary tree with its
private locator. Treat provisioning as its own explicitly authorized action.
Use a trusted, separately provisioned parent under the scoped /home anchor,
outside other Space roots, stores, staging or foreign metadata. Admit only
one direct child per claim. Refuse symlink/bind aliases, mount changes,
unknown or inherited markers, foreign ownership and any occupied
destination, including empty directories. A marker on a copied or moved
directory is evidence to inspect. It cannot make a second owner. Never
attach arbitrary user trees. Accept collision refusal from the kernel
even across two independently authorized stores.
[D4 destination ownership](../D4_BLOCKER_RESOLUTION.md#8-cross-store-destination-ownership-contract) ·
[M2.1 native binding](M2_1_OBSERVATION_CONTRACT.md#native-binding-and-scope) ·
[Linux rename flags](https://man7.org/linux/man-pages/man2/rename.2.html)

Use separate private tags, with M2.3A deterministic array encoding.
`AttachmentIntent = [11,1,RepoId_B32,SpaceId_B16,token_B16,parent_Binding,leaf_B,stage_Native,initial_SnapshotId_B32]`.
Token is freshly randomized. Leaf is one raw path component with the
M2.3A path restrictions. Stage_Native is the exact staged directory
key on the parent mount. AttachmentIntentId is SHA-256 of
`yeokcham/space-attachment-intent/v1`, NUL and canonical bytes.
Limit intent to 16 KiB, 1024 items and depth 8. The prepared locator at
`.yeokcham-v2/attachment.cbor` is
`[10,1,RepoId_B32,SpaceId_B16,token_B16,AttachmentIntentId_B32]`,
max 192 bytes, 7 items and depth 2, with no null or optional fields.
Its digest uses `yeokcham/space-attachment/v1`, NUL and exactly those
bytes. Create-only regular mode-0400 single-link locator in the stage,
under an owner-controlled mode-0700 metadata directory. These are
attachment controls, separate from D4's copy-out DestinationClaim and
the metadata profile's Draft. Physical trust of root/marker admission is
open. The current observer refuses this metadata namespace. A future
owner-aware observer must separately verify the private area and exclude
only exact reserved metadata while preserving/refusing foreign contents.
[M2.1 scope](M2_1_OBSERVATION_CONTRACT.md) ·
[Marker and root probe](../../../python/tests/native_qualification/attachment_probe.py)

1. Under a Space-owned process lock pin the source stage directory and
   trusted destination parent. Traverse below the anchor with constrained
   openat2 and record full native ancestor chains. Refuse overlap by native
   ancestry plus physical marker search within the declared binding, not
   a lexical path comparison alone. Qualify provisioning authority before
   staging; paths outside that authority refuse.
2. Write and fsync the locator, metadata directory, fully staged verified
   ordinary tree and stage parents. Durably bind the exact intent,
   marker, stage and target roots and reserve the attachment in SQLite
   before any publication. A crash before this leaves private unowned
   staging. Never reclaim it automatically.
3. Recheck absence plus native source and destination ancestry. Commit
   Applying before native `RENAME_NOREPLACE` for the whole staged tree.
   Sync both affected parents, re-read exact marker, verify native
   identity and full initial tree, then reopen the anchor chain to see
   the result is still at the bound location. Only then CAS the exact
   pending owner to admitted. A same-name but foreign winner remains
   untouched. SQL progress cannot make a missing marker valid.
4. On interruption inspect both original stage and destination. A verified
   same-attachment destination permits checking and syncing under the
   original request only. Neither move another tree there nor call
   missing or unresolved evidence absent. Sync error or moved binding
   yields `RecoveryRequired` or `LocationChanged`. Keep known/unknown
   physical paths, exact logs and roots. Retirement relinquishes
   execution authority only, with no deletion, adoption or reattachment
   by default.

Native tuple admits only the same boot, unique statx mount ID, device,
kind and opaque Btrfs handle on reopened anchored descriptors.
The root and each ancestor must match the durable binding. Attribute
and timestamp matches do not establish bytes. A changed boot/mount
or unresolved identity yields `RecoveryRequired`; keep historical
SQL readable by request/OperationId and keep original controls and all
roots. Do not rewrite native history, guess the new spelling or restart
mutation. An explicit future reattachment/recovery contract needs its
own authority and tests. Reference coverage includes modeled mismatches;
it does not include reboot, remount, exhaustive interleaving, or
multi-store overlapping provisioning under unrelated administrators.

## Migration stays separate

The inert verified-copy/single-handoff strategy remains preferable for
a later migration. Source and destination identity must match exact
root/ancestor descriptors, marker, database and complete CAS inventory.
Drain all cooperative v1 connections while holding publication then
metadata-access exclusively. Keep both leases until synced handoff,
source writer fence and exact target activation CAS are resolved. A
close/reopen of the DB is required across lease transfer. The chmod
checks fence subsequent cooperative Store admission, while a writable
file description already open can still write. Uncooperative same-user
processes are outside the locking model. If participation or identity
is uncertain, keep the target inert and diagnostic-only.
[Linux open file descriptions](https://man7.org/linux/man-pages/man2/open.2.html) ·
[Linux advisory locks](https://man7.org/linux/man-pages/man2/flock.2.html)

A version-matched v1 archive inspection reference uses clean archived
0600-to-0400 DB mode, version/header, exact schema/RepoId, clean journals,
query-only SQLite, both leases, history/digest checks and complete CAS root
resolution. Read-only access reports pending requests and root uncertainty.
It cannot recover a hot journal, commit a pending Save or activate a
destination. A handoff-capable reader would additionally need exact
locator/source/destination provenance checks. General migration retains
the prior unresolved exclusive locator replacement/stale retry rule,
full CAS inventory and interrupted fsync/role evidence. No migration
capability is consumed by the detached profile.
[Migration and fence evidence](M2_3A1_QUALIFICATION.md)
