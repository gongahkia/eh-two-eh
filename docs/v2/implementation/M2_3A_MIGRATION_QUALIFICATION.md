# M2.3A schema, migration and reference qualification

**SCHEMA_AND_MIGRATION: PARTIALLY_QUALIFIED. M2_3B_READINESS: BLOCKED.**
The disposable checks cover core SQL ownership and a process-interrupted
handoff. Production DDL enforcement, attachment provisioning, version-matched
archived inspection and handoff admission still need a complete qualification.
The production schema, metadata files and executors were outside this tranche.

See the ordered private controls, native proof rules and phase transitions in
the [operation contract](M2_3A_OPERATION_CONTRACT.md).

## Actual v1 and proposed v2

V1 has application ID `0x594B5031`, `user_version=1`, and a format marker
`b"YEOKCHAM-PY-PRIVATE\n1\n" + lowercase RepositoryId hex + b"\n"`.
Five STRICT tables own repository, workspace, request, root and capture facts.
A cyclic deferred association binds capture to its completed request and root.
Original capture request keys, argument bytes, result fields, parents and CAS
identities are historical facts. V1 enforces `version=next_seq` and a cursor at
the last allocation. It admits only a recorded mode-0600 single-link database
and its exact schema under process locks. It checks the raw header under the
exclusive metadata-access lease and treats a lost COMMIT response as uncertain
until inspected by original key. The two examined storage contracts define the
recovery boundary for existing pending requests.
[V1 schema](../../../python/src/yeokcham/private_schema.py) ·
[V1 admission](../../../python/src/yeokcham/private_store.py) ·
[M1b.1 contract](M1B1_STORAGE_CONTRACT.md) ·
[M1b.2 recovery](M1B2_RECOVERY_CONTRACT.md)

Recommend retaining the application ID, creating a distinct immutable
`YEOKCHAM-PY-PRIVATE\n2\n<repo-hex>\n` marker for a new store, and
requiring `user_version=2`, an exact v2 schema allowlist and repository
row version 2 before any API access. DB marker, SQLite header, allowlisted
schema, repository row and migration-role admission must all match.
The v1 reader continues to refuse v2. Explicit SQL BEGIN IMMEDIATE,
COMMIT and ROLLBACK, DELETE journal, synchronous EXTRA, foreign keys and
the qualified runtime profile remain required. Repository-scoped storage
objects and metadata remain private and on the qualified local mount.

The linked SQL is executable **reference DDL** for the generation-zero
proposal. Its row and trigger tests exercise key/composite FK scope,
one active Space owner, serial and generation transitions, proof coverage,
durable results and pin transfer. The following delta specifies the proposed
authorities and required constraints for production review. Rows normalized
from a control must compare with that control on admission. Canonical control
bytes are immutable and authoritative for their exact intent.
[Reference DDL](../../../python/tests/native_qualification/operation_schema.sql)

| Authority | Proposed schema and release/validation rules |
| --- | --- |
| Repository and activation | `repository(singleton PK, identity B32, format=2)` immutable. `store_role(singleton PK, role, handoff_id B32 NULL, handoff wire NULL)` admits once-initialized fresh authority, inert imported destination or active migrated destination. Imported rows require exact immutable Handoff reference/wire and repository equality, with a single allowed inert-to-active CAS after external admission. No writer edits an inert import through ordinary APIs. |
| Scope and cursor | `workspace(id B16 PK, cursor NULL, version, next_seq NULL)` with deferred same-Space capture FK. version and allocation independent. Enforce monotonic CAS, nullable exhausted allocator and durable active-owner guards on ordinary Save and attachment transitions. `attachment(space, token B16, binding, native_root, status)` immutable token and initial binding per generation, one live attachment per Space and one Space per durable native root within this authority. Binding replacement requires explicit location disposition. Ancestor overlap, markers and aliases are physical checks under ownership, beyond a SQL unique path constraint. Bootstrap and complete attachment DDL remain open. |
| Ordinary history | Preserve v1 request/root columns, scope and digests. Existing capture columns preserve their exact imported records. New capture rows select exactly one origin, either v1-compatible completed Save request or an exact consumed operation reservation. Keep a same-Space parent FK with `parent < sequence` and an immutable PK `(workspace,sequence)`. Unchanged creates no occurrence. Append observes current cursor even after historical selection. Keep an append-only association to each completed result. |
| Plan and confirmation | `plan(id B32 PK, space, operation B16 UNIQUE, target_sequence, target_state B32, expected_version, expected_cursor NULL, expected_next_seq NULL, attachment_token, wire)`. Same-Space target and cursor, exact observed State and sealed scope. An immutable `confirmation(operation,generation,intent,wire)` binds the original intent or a separate recovery decision. One active context consumes an immutable Plan exactly once. |
| Operation and progress | `operation(id B16 PK, space FK, plan UNIQUE, kind, key, args B32, phase, serial, generation, origin NULL)`. Unique `(space,kind,key)` within the repository, and a partial unique `(space)` when phase is active. Reference phase integers 0 Prepared, 1 Applying, 2 Materialized, 3 Committed, 4 Completed, 5 Paused, 6 Recovery, 7 Cancelled. CAS asserts serial +1, exact allowed edges and generation advance by 1 only for explicit recovery. Append-only `progress(operation,serial,generation,phase,reason NULL,proof NULL)` gives each acknowledged event a stable record with exact current-row correspondence. The original-key lookup checks immutable arguments before returning a result. |
| Actions and evidence | `action(operation,generation,ordinal,path,wire)` immutable, with exact intent parent and PK `(operation,generation,ordinal)`. `recovery(operation,generation,intent,wire)` immutable, positive generation and scoped pause predecessor. `observation(id B32 PK,wire)`, `pair(operation,generation,ordinal,serial,observation,proof,wire)` and `materialized(operation,generation,serial,observation,proof,wire)` immutable. FKs bind all proofs to scope and intent. A proof references the exact latest eligible pair per ordinal. A trigger requires complete coverage and matching phase/serial, while the typed verifier establishes native membership, full bytes, physical ownership and flush evidence. A count or arbitrary B32 cannot establish those facts. |
| Sequence and result | `reservation(workspace,sequence,operation,generation,purpose)` immutable, PK by occurrence, UNIQUE by owning intent and purpose, same-Space op FK. At reservation CAS advance allocator atomically; committed gaps stay burned. Expected `next_seq` binds admission even though phase-only progress does not advance cursor version. `result(operation PK,workspace,sequence,version)` and operation result/capture FK same-Space. In one transaction publish all required reserved history, select exact result, advance cursor version and bind original key. `retention(operation PK, serial, evidence)` append-only, references retained logical and physical inventory. |
| Roots | Existing v1 request root and new historical capture origins/roots are append-only. Typed plan and operation pin owners use separate FK-backed associations rather than a polymorphic free-form label. `plan_pin(plan,role,state)` and `operation_pin(operation,generation,role,state)` bind exact CAS roots. A `retained_pin` binds identical protected material to `retention`. Under the publication gate, check complete required inventory and transfer in one commit before release. Root SQL references names, so admission verifies actual complete durable closures. Physical stage, installed and retained originals have independent slot/evidence ownership, never inferred from CAS presence. |

Each typed blob needs a length check. Every numeric counter is bounded to the
private control profile. Install UPDATE and DELETE refusals on immutable
facts and protect workspace identity. Keep original requests separate from
restore request namespace and queryable under their original results. Enforce
phase-specific inserts, a unique authorizing event for each progress serial,
exact ordinal coverage/coverage ownership, and immutable completion evidence.
Allow SQL release only after verifying corresponding surviving protection
in the same transaction. Independently check foreign keys, integrity,
reconciliation of roots and captures, no dangling proofs, and no conflicting
active operations at admission. Reject post-validation SQL tampering at the
typed adapter. SQLite constraints do not authenticate the account that writes
SQL or make a false physical proof true.

The prototype omits actual attachment/bootstrap, exact schema admission
and canonical byte-to-row checks. Its modeled result covers original
selection. General recovery result reservations, evidence supersession,
mandatory pin cardinalities, use of allocator CAS across all entry points
and immutability of all production proof/action rows still need executable
negative tests. The SQL test verifies that explicit modeled rows enforce
specific edges. It cannot establish that arbitrary inserted BLOBs represent
physical observations. Keep no persistent recovery authority outside SQLite.
Keep every terminal owner indefinitely in the proposed metadata-only tranche.

## Handoff options

| Strategy | Benefits | Failure windows and decision |
| --- | --- | --- |
| A. In-place transaction | Single database and write gate. A bounded SQLite transaction can preserve history and change DDL plus `user_version` together. Existing DB inode remains. | Commit and FORMAT are separate durable events. Between them old and new writers must refuse. Old reader loses direct access to v1 after conversion unless there is an independent verified archive. More invasive for unsupported and interrupted recovery. Exercise rollback in scratch only. |
| B. New verified inert target, single handoff | Preserves source SQL bytes, exact historical Save IDs and v1 inspection. Destination object writes are create-only. Inert target preparation, original archive and authoritative activation have explicit ownership. | Needs a durable, exclusive cross-directory admission sequence and an inspection reader for the retired mode. Pauses writes during final handoff, can retain two full copies, needs separate open/hot-journal/refusal evidence. Preferred once the unresolved reader and fencing gates close. |

SQLite's online backup API supports a consistent DB copy. It does not copy
or verify immutable object files, lock leases or markers. Read-only URI
mode can inspect a clean, correctly admitted archive. An unrecovered hot
journal needs a separately qualified admission/replay boundary. Never use
`immutable=1` to bypass journal handling for a live or uncertain source.
[SQLite backup](https://www.sqlite.org/backup.html) ·
[SQLite URI modes](https://www.sqlite.org/uri.html) ·
[SQLite rollback/commit failure model](https://www.sqlite.org/atomiccommit.html)

### Proposed single-authority sequence

1. Prepare a distinct, new destination under owner-controlled local Btrfs
   with an inert SQL role and correctly matched v2 format. Bind exact source
   and destination names, open directory identities and a unique transfer
   token. Verify canonical object bytes and full required closure outside a
   SQL write transaction. Stream create-only copies and sync dependencies.
   Never make a mutable database copy by hardlink.
2. Take source exclusive publication gate then exclusive metadata-access
   lease in existing lock order. Drain active v1 operations and connections
   through those gates, recover/verify the exact recognized SQLite source,
   and verify stable source relations and all roots. Any v1 pending request
   blocks promotion in this first profile. Leave its key, frozen args and
   root intact. Prepared inert copies may remain, never become authoritative.
   Bulk copying before the final lock is permitted only with a final exact
   metadata and closure inventory check. Stale inventory leaves the
   candidate inert and the source eligible.
3. Bind the completed inert destination and source database byte SHA-256
   to canonical Handoff. Publish source `HANDOFF` exclusively through a
   synced private temp, create-only publication and parent sync under both
   gates. Freeze comparison against actual root descriptors, version,
   repository and destination control. An existing different locator
   refuses. A matching existing locator is a retry of that exact target.
4. Under those same gates set the verified source database mode from
   0600 to 0400 as the retirement fence. File and source directory fsync
   precede any activation. Confirm the frozen source identity, clean journal
   state, expected content and durable hold of the selected locator. V1
   connections opened later fail the exact mode check even through an
   already-created PrivateStore handle. In-flight SQL must have drained
   before the fence. Existing object-only processes may leave unreachable
   objects unless all relevant access is quiesced. Current SQLite metadata
   is the sole authority and this immutable locator carries no dynamic
   operation state.
5. Recheck source mode, identities, exact locator, complete target and gate
   ownership. Sync required directories and commit activation in target SQL
   using exact-role CAS. On uncertain COMMIT inspect the original bound
   target and token under gates. Preserve both roots and return a typed
   result, including already active for that exact transfer. No rollback
   toggle or second target from the same locator. No activation through an
   unknown format, copied locator, renamed root, wrong inode, foreign target
   or host profile error. This design assumes cooperative, gated store
   adapters and trusted ownership. An owner manually changing the source
   back to 0600 while the target is active is outside that contract.

| Interruption | Recovery decision | Scratch observation |
| --- | --- | --- |
| Before locator publication or with unsynced locator | Source remains authoritative while unfenced. Wait/inspect partial or uncertain locator, do not activate from existence alone. | Inert copied rows were inspectable. Sync-fault production admission remains open. |
| After locator, before fence | V1 still eligible. Destination inert. Retry same locator only, recheck underlying state. If a v1 write changes the frozen source, stop this transfer. | Separate process exited with locator synced. Target activation refused. A real v1 workspace registration then made the frozen source stale and fencing also refused. |
| After fence, before activation | Neither side accepts writes. Confirm exact archived source and bound inert target before retry. No automatic fence removal or competing target. | Production v1 mode gate refused writes in the isolated fence case and modeled target remained inactive. Competing token failed. |
| After activation COMMIT, before acknowledgment | Lookup exact handoff result, v1 archive inspection only, one active destination. | Child exited after target COMMIT. Independent SQL read saw the selected target active and competitor inert. Source database hash matched. |
| Unknown schema, mismatched inode, hot variant or physical uncertainty | Preserve both stores and journals. Accept neither promotion nor fallback write while uncertain. | Basic v1 header refusal and journal rollback tested separately. Complete admission-window coverage remains open. |

No v2 fixture is a complete proposed production migration. The handoff probe
uses canonical reference bytes and disposable v1 source plus two inert
SQL copies. It exercises a restricted lock/identity subset. Production release
must add both real leases, fixed physical identity checks, full CAS-copy
fault injection, durable quiescence and an archive reader that checks exact
v1 schema and identity without re-synchronizing or mutating the archive.
Validate no dual admission with at least two independent writer processes and
one running old v1 Store when transitioning. Sync failure, changed locator
inode, hot-journal admission during handoff, destination ownership, attached
Spaces and reboot recovery remain open. An unfenced v1 writer can advance
after locator publication, rendering the immutable locator stale. A protocol
for starting a later migration while preserving such a failed attempt has
not been frozen. The bounded reference decision leaves v1 eligible and v2
inert. Do not copy a live hot journal or remove leftover copies on failure.

### Version-matched inspection

| Encounter | Read/diagnostic behavior |
| --- | --- |
| Valid active v1 and no fenced handoff | Current exact admission and M1b recovery rules continue. A pending capture uses original key and exact arguments; missing or corrupt closure is reported as such. |
| Clean source fenced and archived | Dedicated v1 archive inspector verifies original RepoId, marker, allowlisted header/schema and current source descriptor, exact admitted Handoff and database digest. Open clean SQLite v1 archive in query-only/read-only mode under gate. Existing v1 `PrivateStore.open` refuses 0400, including an open handle's next connection. A raw SQL scratch reader inspected verified rows; the production version-matched archive inspector remains open. |
| Valid inert v2 | Inspect frozen manifest and copied rows only. Require exact private controls and fingerprint, role and handoff. Writes, Plans and captures refuse. |
| Valid active v2 | Read durable committed history independent of active or paused operations. A pending operation exposes original key, intent, serial, generation and last durable evidence as historical. Physical reclassification requires current qualified reads. An outcome with missing stage or corrupt object remains unavailable or integrity-failed. Relocated root or parent reports LocationChanged and preserves original/foreign material. Committed but not Completed serves historical result and retains original ownership. |
| Interrupted handoff, unknown or mismatched FORMAT/header/role | Diagnostic-only refusal. Report which fact cannot be matched. Never initialize over it, downgrade or infer the winning writer from timestamps or tree bytes. A missing FORMAT means incomplete or unsupported initialization. |
| Hot SQLite journal | Match version/application and exclusive lease using version-appropriate storage admission. Qualified live v1 writer performs SQLite recovery. Archived diagnostic, unknown profile or suspected journal refuses until separately authorized version-matched recovery. Never infer SQL success from files. |
| Physically misplaced and aliased stage | No exchange, rollback, cleanup or installed claim. Preserve expected paths and foreign bytes; report unknown until exact recovery binding. |

Agent Space identity remains the existing WorkspaceId. Resume original
request by key and immutable arguments after loss. Readers inspect committed
history with short SQL and without mutating a paused Space. Only repository
handoff needs a shared write pause. Ordinary observation and native operation
ownership stay Space-local, and short SQL commits serialize writes as needed.
No global generation stales independent Spaces.

## N01–N15 evidence and consumer gates

All 15 retained reference groups passed in external native/SQL fixtures in
this tranche. No group ran against an executor or production v2 schema.
O is the exact original, T the staged/target State and U separate external
work. Inspect native names, complete bytes and identities independently of
the process that attempted the operation.

| Case | Required durable facts | Physical and SQL discrimination, with prohibited action |
| --- | --- | --- |
| N01 staging then crash | Prepared intent, exact actions, stage binding and source/target/safety pins | O at live and T at stage before ordinary writes. Requalify or cancel with retention; never infer that Prepared replaced O. |
| N02 exchange before progress | Applying intent and ordinal, unchanged serial, exact native pre/post images and two slots | Observe T at live and O at retained and sync/verify before advancing once. Never exchange again and move O back. |
| N03 partial multi-file application | Separate action rows, verified pairs, generation and active owner | Enumerate exact pre/post pairs across all actions; protect O, T and partial tree. No new ordinary Save of a partially materialized Space. |
| N04 installed T altered | Postimage ref and fresh observation showing U, safety/retention pins | Pause and preserve U at live, O at retained and T in CAS. No blind restart or overwrite of U. |
| N05 retained O altered through old descriptor | Original retained image and full pairing proof | Rehash even when metadata is unchanged. Pause and retain mutated bytes plus independently protected O when available. No progress based on inode, length or mtime. |
| N06 accepted head changes after Materialized | Materialized proof and future exact public compare-and-swap context | Refuse stale shared commit and preserve both images. Public acceptance controls are outside this private profile. No post-materialization physical replay. |
| N07 success response lost, later U | Original request/result and any incomplete retention handoff | Return historical result or finish metadata retention. Live U is later private work. No second operation, destructive verification or acceptance retry. |
| N08 two stores contest one absent root | Future exact destination claim, scope, no-replace intent and stage owner | At most one winner across stores and aliases. Loser keeps its stage. Equal bytes never transfer ownership. Future copy-out gate. |
| N09 publication before acknowledgment | Future destination ownership, intent and independent target proof | Reverify exact exposed root and full T before progress. Pause on change; do not republish over an existing destination. Future copy-out gate. |
| N10 destination relocated or replaced | Exact ancestry, qualified native token, recovery Location | Preserve relocated matching tree and foreign replacement, report LocationChanged. Never adopt by path or marker alone. |
| N11 aliases and markers | Root bindings, qualifier, future attachment token and destination claim | Refuse nested, aliased, foreign and substituted locations before mutation. Path uniqueness alone is insufficient. |
| N12 existing empty directory | Future verified absent preimage and no-replace action | Existing empty is an obstruction including with an old descriptor. Do not take it over, unlink it or reclassify as absent. |
| N13 real bytes vs metadata | Complete Observation, content IDs and original/target closure | Verify exact bytes even with preserved metadata. Report verified target when incidental evidence differs within the supported limits. |
| N14 fidelity and obstructions | Raw action paths, exact TreeId/subtree closure, modes, targets, bounds and scope | Represent CRLF, binary content, raw names, executability, empty dirs and symlink targets exactly or refuse. Preserve every obstruction. |
| N15 sync/storage/phase fault | Stage/directory flush evidence, serial, complete pins, result and retention facts | Verify actual names/bytes/SQL under original key. Keep uncertainty visible and all roots. No inferred flush, release or Completed from attempted progress. |

The older OCaml case remains `BASELINE-COPYOUT-20261116`. The known stale
OCaml buffer pointer is not reused here. This tranche supplies no new Python
copy-out safety or CI disposition. Full executor-level physical and SQL
faults at every durable boundary, including retained-original mutation and
unexpected later external edits, remain promotion prerequisites.
[M0 matrix](../m0/M0_SAFETY_AND_TRANCHE_GATES.md) ·
[M2.0 diagnosis](M2_0_COPYOUT_DIAGNOSIS.md) ·
[M2.2 reference witnesses](../../../python/tests/restore_qualification/recovery_probe.py)

## Exact private control vectors

The independent small CBOR constructor, retained encoder/decoder and an
external SHA-256 command agreed on all nine canonical byte strings and
typed digest domains. The reference generator emits full hex in order.
Inputs are synthetic logical values with raw `raw-ff` bytes ending in
`0xff`; they do not describe admitted physical content. These byte tests,
scope checks and equality checks do not certify complete semantic parsing
of every control.
[Vector generator](../../../python/tests/native_qualification/operation_vectors.py)

| Tag | Bytes | SHA-256 of ASCII domain, NUL, canonical bytes |
| --- | ---: | --- |
| 0 Plan | 845 | `07798b6c895a15ae09e81b251491d05acc265cab1336116c74ab072834058237` |
| 1 Action | 390 | `999090b87aff59fabdc48d5f21ec859b03839c31c32fe0e290cfa7b7dd31913a` |
| 2 Observation | 342 | `7a2fcb7b8e06f5475610cb30f00b1547b9a2196b79ed247d12550dd9915744ea` |
| 3 Pair | 248 | `14167539aac56587567afa2754f65fea6998d54d72228f7361d68a34a9a54e9b` |
| 4 Materialized | 160 | `8e9eb2c647fea283dc8a169d5c4c585bd22bb02b0932b4c56e1e4edc475954c0` |
| 5 RecoveryIntent | 288 | `d9871d64e84093560809bcea028990d7c32ec5230acf9fac0360d00e67ac2acf` |
| 6 Confirmation | 124 | `724345e672a916e26d7b7de7a2c38c0ffc70863b2e459948027c6abea4e2a510` |
| 7 Request | 106 | `2596c8e059103fe8c825b8b8c2cd3f1a72e87576a3b7a6c4461e9a410a63ad94` |
| 8 Handoff | 336 | `7417eec2b9ad89db75fe5f8798648520819f7589138167bbb1278f366ec24bc6` |

Complete tag-7 hex, with whitespace for presentation:

```text
870701582072727272727272727272727272727272727272727272727272727272727272
72507777777777777777777777777777777700506f6f6f6f6f6f6f6f6f6f6f6f6f6f6f6f
582007798b6c895a15ae09e81b251491d05acc265cab1336116c74ab072834058237
```

## Qualification coverage and reproduction

| Requested cases | Evidence and limits |
| --- | --- |
| 1–6 encoding, errors and stale scope | Nine exact vectors and fourteen typed negatives cover malformed, noncanonical, unsupported, oversized depth, wrong repository/Space, wrong expected state, duplicate and invalid paths. Complete semantic decoder admission and current-closure validation remain open. |
| 7–12 operation association, owner and reservation | Scratch constraints reject duplicate association and second active owner; simultaneous active rows in two Spaces work; allocator advances, cancelled gap burns, exhaustion refuses. Full workspace/cursor/allocator triggers and actual process-native operation ownership remain gates. |
| 13–17 pre/post-COMMIT and Paused | Separate interpreter exit before COMMIT left old facts. Exit after COMMIT retained the original key/result, independently inspected; stale generation and missing proof coverage refused, Paused kept intent. No executor replay; N02 reference uses exact physical pairing and the SQL model rejects post-Materialized physical re-entry. |
| 18–20 retained mutation and root transfer | Retained N05 mutation and actual byte check, atomic rollback of provisional transfer, completed transfer and rejected release with no surviving owner. Full owner cardinality and physical cleanup remain outside the prototype. |
| 21–26 v1 copy, pending, crash, refusal and hot journal | Real disposable v1 rows and exact argument digests survive inert copy. The scratch activation guard refused an incomplete pending request and its root remained readable. A subprocess interrupted rollback-journal DDL after a forced 4 MiB spill. The pre-reopen journal magic was present and current v1 reopened, removed the journal via SQLite recovery and returned the exact original rows. A separately committed v2 header was refused without changing bytes. Raw versioned readers inspected clean stores. Production v2 admission, other hot-journal header orderings and archive guard are open. |
| 27–30 invalid root, independent progress, original key and no worktree changes | Identity/alias and movement tests in retained native witnesses; exact scope checks; two independent modeled Spaces; original-key durable replay and changed association refusal. Ordinary working trees were not used. Persistent attachment and cross-process real-v2 concurrency remain open. |

The native handle probe pinned directory, regular file and symlink
descriptors. The regular entry retained inode `2972983` and opaque
handle `375d2d0000000000030100000000000049160000` across rename. The
new byte-identical entry at the old name had inode `2972986` and handle
`3a5d2d0000000000030100000000000049160000`. Both reported mount ID
`2147483996`. This is same-kernel, same-mount evidence only. These
descriptors were never used to mutate a user tree.
[Handle probe](../../../python/tests/native_qualification/operation_handle_probe.c) ·
[SQL probe](../../../python/tests/native_qualification/operation_sql_probe.py)

Actual host was Linux x86-64 kernel `7.2.15-1-omarchy`, glibc 2.44,
CPython 3.14.8 with the existing admitted linked SQLite 3.54.0,
source ID `2026-10-09 15:46:58 be8d059e9a49089ab2dce5ed26dd87aaf598fdc5fbe0b107c0dd758464bcalt1`.
Private-store and native fixtures were on local noatime Btrfs, and
alternate-mount fixtures and build artifacts on tmpfs. SQL subprocess
interruption and available sync evidence say nothing about resistance to
physical power loss, firmware, controller caches or another platform.

Use the qualified Python, new external Btrfs fixtures and separate external
tmpfs build directory. All commands ran with exit code 0. The final pytest
result was **574 passed in 183.30 s, zero failures/errors/skips**, including
**545 successful Hypothesis examples**. The new standalone probes reported
**9 vector matches and 14 negative checks** and **33 SQL/ownership checks**.
The retained standalone probes reported **15 N01–N15 groups and 30 native
cases**. Counts describe separate executions.

```sh
PYTHONPATH=python/src "$TEST_PYTHON" -B python/tests/native_qualification/operation_vectors.py
PYTHONPATH=python/src "$TEST_PYTHON" -B python/tests/native_qualification/operation_sql_probe.py "$BTRFS_FIXTURES"
cc -O2 -Wall -Wextra -Werror python/tests/native_qualification/operation_handle_probe.c -o "$SCRATCH/operation-handle"
mkdir "$BTRFS_FIXTURES/handles" "$BTRFS_FIXTURES/handles/d"
printf 'exact bytes\n' > "$BTRFS_FIXTURES/handles/f"
ln -s f "$BTRFS_FIXTURES/handles/s"
"$SCRATCH/operation-handle" "$BTRFS_FIXTURES/handles" f d s
mv "$BTRFS_FIXTURES/handles/f" "$BTRFS_FIXTURES/handles/moved"
printf 'exact bytes\n' > "$BTRFS_FIXTURES/handles/f"
"$SCRATCH/operation-handle" "$BTRFS_FIXTURES/handles" f d s moved
cmp "$BTRFS_FIXTURES/handles/f" "$BTRFS_FIXTURES/handles/moved"
cc -O2 -Wall -Wextra -Werror -fPIC -shared \
  python/tests/native_qualification/probe_linux.c -o "$SCRATCH/native-probe.so"
"$TEST_PYTHON" -B python/tests/native_qualification/native_probe.py \
  "$SCRATCH/native-probe.so" "$BTRFS_FIXTURES" "$SCRATCH"
"$TEST_PYTHON" -B python/tests/restore_qualification/recovery_probe.py \
  "$SCRATCH/native-probe.so" "$BTRFS_FIXTURES" "$SCRATCH"
PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1 \
  HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp" "$TEST_PYTHON" -m pytest \
  python/tests -p no:cacheprovider --basetemp="$BTRFS_FIXTURES/regression" \
  --hypothesis-show-statistics --junitxml="$SCRATCH/regression.xml"
ruff check --no-cache python/tests/native_qualification/operation_{sql_probe,vectors}.py
ruff format --check --no-cache python/tests/native_qualification/operation_{sql_probe,vectors}.py
python3 -B tools/check_doc_links.py
git diff --check
git diff --cached --check
```

## Preservation and next gate

Starting HEAD was `9b83ee4dc7f9fe49a2b062c3586f0e960a88ea0c`, with nine
staged M2.2 paths. External commit `6b62b74dae4eccf0695725c9b5fb9aa614da39e9`
recorded those staged versions and an intermediate snapshot of the six
M2.3A additions. The final report and expanded scratch SQL probe were then
verified in the working tree. All 580 pre-existing SHA-256 hashes and
modes matched. Their Git index entries also matched the starting inventory.
Neither production code nor live stores were changed by M2.3A. This tranche
performed no staging, commit, reset, cleanup or history mutation.

Before M2.3B authorization, approve the same-boot and same-mount metadata
profile, close attachment ownership and canonical admission, complete and
falsify the strict v2 DDL and root invariants, and qualify the archive
reader and single-writer handoff with both leases and real faults. Then
limit M2.3B to version-matched controls/SQL, private request/reservation
and recovery inspection, and separately reviewed migration in disposable
stores. No ordinary-file mutation, copy-out, public controls, GC or automatic
cleanup. M2.3C requires its own authorization and production-level N01–N15
and preserved/native full-byte isolation of the historical defect.
