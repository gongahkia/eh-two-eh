# M2.3B.14 Explicit Recovery admission

Fresh `attached-recovery-v1` stores can prepare and confirm an explicit Recovery while the original restore is paused. The original key, Operation ID and Space owner carry forward.

1. Call `prepare_recovery(space, key=..., expected_serial=...)` with the original restore key and current pause serial. The writer captures the qualified live tree and exact earlier private stage, including unexpected entries and changed retained originals. It verifies that each original on a displacement path is still accounted for by native identity. Unavailable or unverified evidence keeps the existing pause in force.
2. The proposal durably pins both complete States and their evidence under the original owner. It binds the original staged Plan, original safety State, paused serial, proposed generation and confirmation nonce. The proposal uses the contract’s mode 0, with the observed State as its result and an empty action list. `inspect_recovery_intent` and `read_recovery_tree` make the pinned material available for review.
3. Pass the exact `RecoveryConfirmation` to `begin_recovery`. It binds the Operation ID, generation, recovery intent digest and nonce. The writer rechecks the live and earlier-stage evidence before one SQLite transaction admits the generation and records Recovery progress. The first confirmation admits generation 1. Later confirmations increase it by one under the same owner.
4. A stale proposal can be set aside with `pause_recovery`, which records a fresh pause serial and keeps the earlier pins. The same method pauses an admitted generation. Draft and confirmation retries with their original inputs return the historical records, including after later generations.

This slice ends at confirmed Recovery. The Space remains owned and file placement stays as observed. A pause after Materialized retains its existing metadata-only resume path. Earlier store profiles keep their existing formats. [Recovery API](../../../python/src/yeokcham/restore_recovery_store.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

The 11 focused cases passed. They covered original-owner replay, a second generation, stale confirmation, changed retained bytes, an unlocated original, foreign stage entries, the frozen RecoveryIntent vector and refusal after Materialized. Direct SQL checks required the exact proposal and Recovery event. SIGKILL tests covered a lost draft reply and interruption before confirmation commit, during SQLite journal sync and after commit before reply. [Store tests](../../../python/tests/test_restore_recovery_store.py)

The full regression passed all 809 Python tests in three groups, with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation links, the nine retained control vectors and the ownership probe passed.

The isolated sdist and wheel built successfully. The installed wheel recovered the confirmed generation after a lost reply, read the unexpected live bytes and retained raw symlink from their pins, and kept the Space owned. All eleven predecessor schema hashes matched.

Run on admitted Linux x86-64 noatime Btrfs with CPython 3.14.8 and SQLite 3.54.0. Place `SCRATCH` outside the checkout.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
"$TEST_PYTHON" -m pytest -p no:cacheprovider python/tests \
  --basetemp="$SCRATCH/full" --hypothesis-show-statistics --junitxml="$SCRATCH/full.xml"
"$TEST_PYTHON" -B python/tests/native_qualification/operation_vectors.py
"$TEST_PYTHON" -B python/tests/native_qualification/ownership_control_probe.py
ruff check --no-cache python/src python/tests
ruff format --check --no-cache python/src python/tests
mypy --strict --cache-dir "$SCRATCH/mypy" python/src
make docs-check
git diff --check
```
