# M2.3B.5 durable restore Plan intent

The fresh `attached-plan-intent-v1` profile records the exact inputs for a restore on an attached Space. The original request key, attachment, current Save preimage and selected historical Save survive process interruption in one SQLite authority. These records are durable intent. An executable Plan still requires a fresh verified attached observation, a safety State, a complete private stage and the action inventory defined by M2.3A.

## Admission and retention

- `RestorePlanStore.initialize` creates a fresh store with its own FORMAT and exact schema allowlist. Existing attached-reference-v1, detached-pending-v1 and private v1 stores retain their formats and matching readers. The attachment writer and existing private Save writer are reused for the new profile.
- `record_plan` accepts the expected Space state, exact attachment claim and seal, target Save and its State, and the original 1–128 byte request key. On a new request it verifies the complete source and target object closures, checks current native placement, and checks the exact Space and attachment again in the write transaction. Placement verifies the attachment holder and marker. Ordinary file contents are outside this intent record.
- The immutable SQL row associates the canonical intent with a key unique to its Space. SQL binds both Save/State pairs by exact foreign key, requires the recorded attachment and seal to belong to that Space, and checks the cursor, version and allocator at insertion. The intent identity is unique, so the same inputs cannot acquire a second request key. The referenced Saves retain the historical roots. The record allocates neither a Save nor an operation phase.
- On replay, the original key resolves the historical intent before comparing the current cursor or native placement. Changed supplied inputs return `RequestMismatch`. An unchanged retry can return the same intent after later Saves or relocation. `RestorePlanReader.inspect_plan` checks the canonical projection and its exact historical associations independently, without opening working files.

The private intent wire is a bounded canonical CBOR array:

```text
[13, 1, repository_B32, space_B16, claim_B32, seal_B32, attachment_token_B16,
 expected_version, source_sequence, source_state_B32, next_sequence_or_null,
 target_sequence, target_state_B32]
```

The maximum encoded size is 512 bytes. Its identity is SHA-256 over `yeokcham/restore-plan-intent/v1\0` followed by the exact wire bytes. `RestorePlanIntentId` is a distinct type. The original key is an immutable SQL association and remains outside the wire preimage, allowing SQL to reject a second key for identical intent. The frozen M2.3A executable Plan wire and PlanId domain retain their original meanings.

[Intent codec](../../../python/src/yeokcham/restore_plan_intent.py) · [Store API](../../../python/src/yeokcham/restore_plan_store.py) · [Schema](../../../python/src/yeokcham/restore_plan_schema.py) · [Executable Plan contract](M2_3A_OPERATION_CONTRACT.md)

## Verification

The two initial RED runs failed on the missing codec and store. The first storage run found that a recovered attachment writer could refuse its own Space read when SQLite left a cold rollback journal. The separate recovery fix lets the admitted writer use SQLite's read-only VFS path to distinguish cold and hot journals. The standalone reader keeps its strict sidecar refusal. Both activation rollback cases and the Plan rollback test passed after the fix.

The focused run passed 42 tests, including 11 intent/vector tests, seven persistence tests and 24 attachment writer tests. The persistence tests exercised actual process death at journal sync, lost response after commit and two concurrent original-key retries, with one retained intent. Separate fixtures verified binding and root refusals, a damaged projection, read access after relocation, and independent Space keys. The installed wheel recorded and reopened a Plan intent using fresh disposable Btrfs directories. [Persistence tests](../../../python/tests/test_restore_plan_store.py) · [Control vectors](../../../python/tests/test_restore_plan_intent.py)

The full regression passed 666 tests with zero failures, errors or skips, including 553 Hypothesis examples across 17 properties. All nine retained operation control vectors and the ownership probe passed. Ruff lint and formatting, strict mypy, documentation links and whitespace checks passed. The sdist and wheel built from an external source copy. The earlier detached and attachment DDL fingerprints matched. All 641 original file modes and 636 original hashes matched the starting inventory. The five scoped changes to existing files are the handoff, the shared attachment reader and writer, the transaction label in the detached store, and the attachment rollback test.

Run with the admitted Linux x86-64, CPython 3.14.8 and SQLite 3.54.0 profile. `SCRATCH` must be an external disposable path on the qualified noatime Btrfs mount.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
"$TEST_PYTHON" -m pytest -p no:cacheprovider python/tests \
  --basetemp="$SCRATCH/full" --hypothesis-show-statistics --junitxml="$SCRATCH/full.xml"
ruff check --no-cache python/src python/tests
ruff format --check --no-cache python/src python/tests
mypy --strict --cache-dir "$SCRATCH/mypy" python/src
make docs-check
git diff --check
```

## Continuation

Qualify attached observation and retained stage inputs before deriving the full executable Plan from a recorded intent. Recheck the Space preimage and target roots at that boundary. The next SQL ownership step must preserve the original request and existing intent while retaining the safety State and any later displaced bytes across Prepared, Applying, Materialized, Committed, Completed and Paused. Restore execution and migration remain gated. [Operation lifecycle](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)
