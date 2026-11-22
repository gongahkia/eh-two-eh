# M2.3B.1 detached metadata admission report

**Verdict: BLOCKED. Gate: BLOCKED_BY_DETACHED_CONTRACT.**

Prompt 18 requires a pending Save request and its exact root to survive
independently of a completed Save. The qualified six-table `detached-v1`
schema cannot represent that committed state. The gate stopped before
production TDD. The earlier positive results for atomic completed Saves
and detached drafts still hold within their tested reference scope.
[Detached contract](M2_3A1_GATE_CLOSURE.md) ·
[Prior qualification](M2_3A1_QUALIFICATION.md)

## Exact contradiction

The qualified store identifies itself with
`YEOKCHAM-PY-PRIVATE\n2\n<lowercase RepoId hex>\n`, application ID
`0x594b5031`, `user_version=2`, and repository profile `detached-v1`.
Its exact schema allowlist includes six STRICT tables: `repository`,
`space`, `save_request`, `save`, `restore_draft` and `draft_close`.
The contract expressly rejects extra schema objects.

- `save_request` has no request-state column. `changed`, `result_seq`
  and `result_version` are all required. Its deferred foreign key
  `(space,result_seq) → save(space,seq)` makes a Save result mandatory
  when the request COMMITs. `request_no_update` rejects later mutation of
  the request.
- `request_preimage` admits either a changed request for the next
  sequence or an unchanged request for the selected, already existing
  Save of the exact same State. Inventing an unchanged result for a
  different State would violate the trigger and misreport history.
- `save_insert` checks exact corresponding request, parent, snapshot and
  Space. `save_advance` advances the cursor, version and allocator only
  on insertion of that Save. A draft references two already committed
  same-Space Save/State pairs. Its closure record adds no ownership
  transition and is not an available pending-Save slot.
- The detached reference stages and verifies objects before BEGIN, then
  inserts the request result and Save in the same transaction. After
  losing a response, it looks up the original key. The qualified result
  is either an exact committed result or verified absence. Staged CAS
  bytes alone have no authoritative request owner.

Prompt 18 Phase A requires pending and completed requests and independently
inspectable pending roots. Phase C retains pending-root protection.
The inspection and fault requirements explicitly include a committed
pending request/root, incomplete objects, and separate Save completion.
Existing v1 has the information to do this. Its `append_capture` commits
a `request` with null result fields and an exact `root` before object
publication. V1 subsequently verifies the closure and atomically
completes the request, Save and cursor transition. The v1 behavior and
argument digest remain applicable to v1 unchanged. Reusing the digest
does not add the v1 lifecycle to the detached DDL.
[Detached exact schema and ownership](M2_3A1_GATE_CLOSURE.md#exact-detached-schema-and-request-behavior) ·
[DDL request, Save and draft tables](../../../python/tests/native_qualification/fresh_v2_reference.sql#L14) ·
[DDL request guards](../../../python/tests/native_qualification/fresh_v2_reference.sql#L71) ·
[Reference `record` and child](../../../python/tests/native_qualification/fresh_v2_probe.py#L294) ·
[V1 `append_capture`](../../../python/src/yeokcham/private_store.py#L675) ·
[V1 recovery boundaries](M1B2_RECOVERY_CONTRACT.md#recovery-boundaries)

## Independent gate witness

The exact local DDL ran in a newly initialized disposable Btrfs store.
An independent SQLite reader checked rows, integrity and foreign keys
after each relevant boundary. The object verifier checked the exact
canonical State closure independently of the metadata. The process exit
was in a separate interpreter via `os._exit(73)`.

| Attempt | Observed result |
| --- | --- |
| Insert an intent with the three result fields unset | `SQLITE_CONSTRAINT_TRIGGER`, `request requires exact current inputs`. `PRAGMA table_info(save_request)` confirmed all three fields are declared NOT NULL and there is no state column. |
| Insert a precomputed changed result row and COMMIT it alone | INSERT succeeded inside the transaction. COMMIT refused with `SQLITE_CONSTRAINT_FOREIGNKEY`. Rollback left zero requests, zero Saves and `(version,cursor,next_seq)=(0,NULL,0)`. |
| Exit after request INSERT before COMMIT, with the complete State already present in CAS | A fresh connection recovered zero requests and zero Saves, with the unchanged Space tuple `(0,NULL,0)`. The immutable closure remained readable. There was no original key to inspect as Pending. |
| Insert exact request and Save, COMMIT, then exit before replying | One request and one Save survived. The exact argument digest, key, parent, State and Space matched the input. Space became `(1,0,1)`. |
| Use the existing Save as an unchanged placeholder for a different State | `SQLITE_CONSTRAINT_TRIGGER`, `request requires exact current inputs`. |
| Existing v1 reference control with missing input closure | Reopening found the committed original key, digest and exact matching root, all result fields null, and no capture for the key. Independent verification returned `Unavailable` for that root. |

To reproduce the decisive SQL boundary, initialize a disposable store using
`initialize()` from the existing fresh-v2 reference probe. Use the
qualified interpreter with `PYTHONPATH=python/src:python/tests/native_qualification`
and use the exact BLOB sizes below. The trigger checks preimage/result
relationships. CAS publication is immaterial to this particular structural
refusal. For the subprocess witness above, the published bytes were real
canonical objects and passed the existing whole-closure verifier.

```sql
PRAGMA foreign_keys=ON;
PRAGMA recursive_triggers=ON;
BEGIN IMMEDIATE;
INSERT INTO save_request
  (space,key,digest,expected_version,parent,snapshot,changed,result_seq,result_version)
VALUES ((SELECT id FROM space ORDER BY id LIMIT 1), x'01',
        zeroblob(32), 0, NULL, zeroblob(32), 1, 0, 1);
COMMIT;
-- FOREIGN KEY constraint failed, although the individual insert succeeded.
ROLLBACK;
SELECT count(*) FROM save_request;  -- 0
SELECT count(*) FROM save;          -- 0
```

## Scope and next gate

The reports and DDL already specify useful completed-only behavior.
They also retain draft replay, exact two-Save scope, closed-draft history,
and unchanged root ownership. The pending requirement is consumed by
ordinary Save and read-only recovery. It cannot be bypassed by omitting
a future attachment or executable-operation feature.

Recommend preserving the requested pending semantics and separately
qualifying a pending-aware schema before retrying M2.3B.1. A smallest
candidate keeps six tables and revises `save_request` to admit an initial
durable claim with unset result fields. Freeze its original key, digest,
State and Space preimage. That row owns the pending root even when its
closure is missing. Allow exactly one guarded transition to the final
result, with Save identity, cursor and root ownership established in
the same COMMIT. Keep failed or stale claims inspectable under the
original key. Independently qualify the changed DDL, profile admission,
interruption before and after each COMMIT, and retention. This is a
proposed amendment and requires separate authorization.

If retaining the exact current schema takes precedence, explicitly
authorize a completed-only tranche instead. Its restart outcomes would
be verified absence or the historical committed result. Before COMMIT,
callers would need to retain the original inputs for retry, and
unowned staged objects would remain eligible only for reverified use.
Remove the pending-state, pending-root and pending-COMMIT obligations
from that narrower contract before starting production RED.

No production modules, public API or in-repository tests were created.
Production RED, GREEN, REFACTOR, wheel/source builds and installed-wheel
verification were not entered. The scratch witness checks contract
admission only. It does not count as production fault or power-loss
qualification.

| Stage gate | Result |
| --- | --- |
| Detached fresh-v2 production metadata | BLOCKED |
| Persistent Space attachment | PARTIAL, unchanged reference qualification |
| Durable executable restore operations | BLOCKED |
| V1-to-v2 migration | BLOCKED |

## Verification and preservation

Host: Linux x86-64 `7.2.15-1-omarchy`, local noatime Btrfs, CPython
3.14.8 and the admitted linked SQLite 3.54.0 build. Re-ran the intact
fresh-v2, archive/fence, control, attachment and native reference probes
with disposable external fixtures. All nine canonical vectors matched.
The original 14 and additional 63 encoding/shape negatives and one
cross-record negative passed. All 13 fresh and 33 earlier SQL checks,
18 attachment checks, 30 retained native cases and 15 N01–N15 reference
groups passed. The existing fresh-v2 two-process probe again exercised
independent Space progress and pre/post-COMMIT exit.

The intact pytest suite passed **574 tests in 183.98 seconds**, with
zero failures, errors or skips. Hypothesis reported **545 passing
examples across 16 properties**. Pytest ran with `-p no:cacheprovider`
and external Btrfs `--basetemp`, external Hypothesis storage and
external JUnit output. Ruff lint and format passed on all 35 Python
source and test files. Strict mypy passed on the 15 existing production
source files. Documentation links and both Git diff checks passed.

Starting and ending HEAD were `6b62b74dae4eccf0695725c9b5fb9aa614da39e9`.
All 593 pre-existing file SHA-256 hashes and modes matched. The index
matched byte-for-byte. Both previously unstaged edits and all seven
previously untracked qualification artifacts were preserved. This
report is the sole addition. All writable SQLite/native fixtures and
fault artifacts were external and disposable. Existing v1 code, SQL,
canonical fixtures and active stores were untouched.
