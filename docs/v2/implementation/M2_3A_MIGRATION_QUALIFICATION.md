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
| After locator, before fence | V1 still eligible. Destination inert. Retry same locator only, recheck underlying state. | Separate process exited with locator synced. Target activation refused. |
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
Spaces and reboot recovery remain open. Do not copy a live hot journal.
Do not clean or remove leftover copies on failure.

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
