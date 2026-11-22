# M2.3B.1R pending-aware detached contract

**Gate: PENDING_AWARE_CONTRACT_QUALIFIED** on the existing Linux x86-64,
local Btrfs, CPython 3.14.8 and exact SQLite 3.54.0 profile.
The sole authority is one private SQLite database and its canonical
immutable object directory. The amendment applies to fresh stores only.
[M2.3B.1 blocker and former schema](M2_3B1_REPORT.md) ·
[M2.3A.1 detached rules](M2_3A1_GATE_CLOSURE.md)

## Reproduced failure and selected design

The earlier `save_request` required three nonnull result fields and
an eventual same-Space Save FK. The old preimage trigger refused a
null-result request. A populated changed result without the Save
passed INSERT but failed COMMIT with `SQLITE_CONSTRAINT_FOREIGNKEY`.
Exiting before COMMIT left no request or root authority, even with a
verified State in CAS. A completed request plus Save committed and
survived exit as expected. A separate v1 control retained an incomplete
pending request and independently reported its missing closure.

Select Option A, one guarded request row plus an immutable root row.
Spend one extra table on an independently inspectable ownership edge.
Deferred FKs in both directions require the exact `(Space,key,State)`
pair at claim COMMIT. A single guarded Pending → Completed SQL UPDATE
can produce the Save and advance its Space through triggers. The root
row is never replaced, deleted, transferred or changed. This preserves
the original intent and the one final result together for audit.

Option B can work if every changed Save has a reciprocal, guarded
association to the immutable completion row. A raw-SQL counterexample
with intent → optional-completion and Save → intent admitted a Save
with no completion while all FKs passed. Option B therefore needs the
additional completion table and exact reciprocal relationship, including
a distinction between the newly allocated Save and an unchanged
reference to an earlier Save. Option A has one narrow mutable edge, one
original-key lookup and no replaceable ownership. The scratch tests
separately rejected mutation of that edge's immutable columns, reversal,
and rewriting a completed result.
[Reference probe](../../../python/tests/native_qualification/pending_reference_probe.py) ·
[Exact DDL](../../../python/src/yeokcham/detached_schema.py)

## Format and profile

The new marker is exactly
`b"YEOKCHAM-PY-PRIVATE\n2\ndetached-pending-v1\n" + repo.hex().encode("ascii") + b"\n"`.
Use application ID `0x594b5031`, user_version 2 and repository profile
`detached-pending-v1`. The marker discriminates the old detached
scratch format before opening any on-disk SQLite connection. The
header, owner, binding, exact profile and SQLite schema also must
match. Initialization exclusively creates an absent private directory,
commits the schema, syncs the constituent files/directories, and
publishes and syncs the marker last. An incomplete or unsupported
store refuses. There is no reinterpretation or upgrade.

Use STRICT tables, DELETE journaling, synchronous EXTRA for writers,
explicit transactions, foreign keys and recursive triggers. The
last setting is required for immutable-row protections to apply to
REPLACE's deletes. The adapter checks the mode pragmas on each
connection. Authority assumes private owner-controlled files and
cooperative clients using qualified locks and SQLite connections.
Version 1 retains its schema, admission, APIs and bytes.

## SQL authority

| Table or guard | Owned facts and transition |
| --- | --- |
| `repository` | Immutable identity and profile, installed once during initialization. |
| `space` | One cursor, version and allocator per Space. The cursor FK binds an existing Save in that Space. Only the guarded insertion of an exact newly allocated Save advances these fields. No navigation and no reservations. Null allocator represents exhaustion and is never reset. |
| `save_request` | One 1–128-byte original key per Space. Frozen digest, parent, version and exact target State. INSERT accepts only Pending at the current preimage. All three result fields are null in Pending and required in Completed. Only one legal UPDATE changes phase and result, with every original field unchanged. Completed rows and results are permanent. |
| `root` | Immutable exact State reference under `(Space,key)`. Reciprocal deferred composite FKs require both the exact request and this root at each transaction boundary. Phase and physical availability are not duplicated in this row. |
| `save` | Immutable `(Space,seq)`, exact earlier same-Space parent, State and originating completed request key. Unique originating key. Insertion requires its own exact changed result, current preimage, and available sequence. |
| `restore_draft`, `draft_close` | Retained exact diagnostic source and target Save/State FKs, canonical Draft ID, original key and optional immutable close fact. Insertion checks the current preimage; closing changes no history, root or cursor. No attachment, native phase or executable record is representable. |

The original Save digest is SHA-256 of ASCII
`yeokcham/private-request/m1b1`, a NUL, and canonical CBOR
`[1, WorkspaceId bytes, expected_version, parent_or_null, SnapshotId bytes]`.
The cursor and version bind the original request. The tracked allocator is
checked against the live preimage for a new or pending write; it is an
allocation guard distinct from the frozen digest fields. Completed replay
uses the original digest and result rather than requiring a current
preimage. The detached draft's qualified encoding and hash are retained.

## Lifecycle and adapter authority

1. Take the Space writer lock then shared publication protection. In a
   short BEGIN IMMEDIATE transaction resolve original-key ownership,
   reject argument mismatch or stale preimage, and INSERT Pending and the
   exact root together when no key exists. A Save is never allocated at
   claim. A committed Pending root describes an exact State request and
   can have missing physical bytes.
2. Release SQL before asking the resolver for objects. Publish with the
   retained create-only ObjectFiles path, syncing objects and directory
   as required. Independently verify the complete canonical closure
   by reading from CAS while publication protection still holds. A
   failed/incomplete attempt retains the first request and root.
3. In a new short transaction revalidate original request/digest,
   root, preimage and allocation. The request UPDATE's BEFORE trigger
   requires correct completion. Changed completion uses the next
   sequence and expected version increment, and the AFTER triggers
   insert the Save and advance the cursor within that transaction.
   Unchanged completion must point to the current Save of the exact
   same State; it adds neither a Save nor a cursor change. No closure
   stream runs under a SQL transaction.
4. On interrupted or uncertain COMMIT recover SQLite and use the same
   key, Space, State and preimage. A recovered Pending row with current
   preimage continues, stale Pending refuses and remains inspectable,
   and Completed replays the original result after independent closure
   verification. Recovery of a previously observed request also syncs
   the database directory before acknowledging replay. An original key
   used with different frozen arguments refuses RequestMismatch. An
   orphan object conveys no request, ownership, or Save.
5. Read-only inspection uses query-only SQLite with short snapshots,
   a bounded history or root page, and independent content verification
   after releasing the SQL connection. It reports request phase
   separately from closure availability. It refuses journal sidecars
   when opening read-only. A writer can recover a private regular
   rollback journal for the admitted profile. Queries on the admitted
   writer still open read-only SQLite connections. SQLite can read past
   a cold journal left by recovery and returns a typed refusal for a
   hot journal that needs a write. The adapter never removes a journal
   itself. No GC consumes these roots.

SQL validates logical authority and exact row relationships. It cannot
measure object bytes or their fsync state. A structurally correct
completion crafted through direct SQL is not evidence of recoverable
contents. The sole write adapter checks closure before using the
transition; readers and replays distinguish incomplete or corrupt
contents without recalculating or changing historical metadata.

## Independent evidence

The selected DDL, before production code, matched SHA-256
`a34b4e2d75d646f5a2ec7baaf1f52cff6ae872847438cdbbed3a22408e22693b`.
The scratch oracle used raw SQLite and separately verified canonical
content. It passed 22 structural refusal cases, cross-process same-key
ownership with two claimants, changed-digest detection, stale-intent
retention, changed/unchanged completion, same-Space draft binding and
closure retention. An independent observer detected both missing and
corrupted completed objects without changing their request phase.

Ten separate-process fault cases covered exit before and after pending
COMMIT, interrupted staging, exit after object publication, exit before
completion COMMIT, death at actual journal sync inside COMMIT, real
IOERR and FULL injection, a competing SQL writer yielding BUSY, and
lost response following successful completion. Independent SQLite
integrity, exact root, cursor and Save comparisons and closure checks
established the recovered state. Surviving Pending intents subsequently
completed under the same original key. The probe and production
qualification do not establish physical power-loss behavior.
[Verification report](M2_3B1R_REPORT.md)
