# M2.3B.18 Plan and confirm Restore safety State

Fresh `attached-restore-safety-v1` stores can prepare **Restore safety State** from an exact pause before Materialized. The plan targets the original pre-restore working State, including work captured before the original restore.

1. Call `prepare_restore_safety(space, key=..., expected_serial=...)` with the original restore key and paused serial. The writer captures the complete current working tree and the earlier private stage. It locates displaced originals by native identity and stores their bytes and observations alongside unexpected current work.
2. The writer computes the complete affected path list and ordered actions for the safety State. Each action binds the live parent, exact file or directory preimage, and private slots for its staged copy and displaced original. The writer copies the replacements into a nonce-named candidate, verifies and syncs them, and records the immutable plan and object pins in one SQLite transaction. The plan can be inspected with `inspect_safety_plan`. The captured working tree and earlier stage can be read with `read_recovery_tree`.
3. Call `begin_recovery` with the same key and paused serial and an explicit `RecoveryConfirmation` for this operation, generation, intent digest and nonce. The writer rechecks current files, retained originals, action preimages, and exact staged copies. One SQLite transaction records the confirmed generation while keeping the Space under the original owner. Edits or substituted stage entries require observation and confirmation of a fresh plan. Retries of the original key and serial return the recorded plan or confirmed generation.

This milestone ends at confirmed Recovery. Live paths and the Save cursor stay as they were. If a separate Save is needed to preserve the captured recovery source, this step checks allocator capacity. The next physical execution step must reserve that Save when needed and safely publish the exact candidate at its numbered stage before any move.

[Restore safety API](../../../python/src/yeokcham/restore_safety_store.py) · [SQLite schema](../../../python/src/yeokcham/restore_safety_schema.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

The eleven focused cases passed. They covered installs, exchanges, retained-only paths, exact confirmation, unexpected files, changed retained work, same-bytes stage substitution and occupied stage names. A later Keep current files Recovery reached Done and retained the earlier safety-plan pins. Direct SQL rejected a draft without its stage, a confirmation event without its exact generation, and a generation paired with the other recovery mode.

Four SIGKILL cases covered a draft interrupted before commit, a lost draft reply, confirmation interrupted during SQLite journal sync, and a lost confirmation reply. Reopening preserved the active owner and exact committed records. A draft that never committed left its original candidate in place and retried into a fresh private candidate. [Store tests](../../../python/tests/test_restore_safety_store.py)

All 854 collected Python tests passed across the regression groups and the focused run, with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation checks, the nine frozen operation vectors and the ownership probe passed.

The isolated sdist and wheel built successfully. The installed wheel replayed confirmation after a lost reply, retained the raw symlink bytes and original inodes, and read the captured unexpected work without moving it. All fifteen predecessor schema hashes matched.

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
