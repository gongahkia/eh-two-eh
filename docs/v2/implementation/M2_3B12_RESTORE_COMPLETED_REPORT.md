# M2.3B.12 Done and final retention

**Done** is the user-facing label for `Completed` in fresh `attached-completed-v1` stores. **Switched** selects the target Save and publishes any safety Save. **Done** transfers the restore’s retained files and object references to its final owner so the Space can accept the next Save or restore.

## Final retention and retry

1. Call `complete_restore(space, key=..., expected_serial=...)` with the original restore key and current Switched serial. The writer checks the durable switch and pinned objects. It verifies the exact private generation, the expected slot names, and the bytes, recorded modes and native identities of every retained original and descendant. It syncs the retained tree and checks the same inventory again.
2. One SQLite transaction records the exact switch, generation and retained State under the terminal owner, transfers its object pins and appends the Done event. The active Space owner disappears when that event exists. All checkpoints, the staged Plan, acknowledged pair proofs, the Materialized proof and any safety Save remain available. Private retention is indefinite.
3. An unverified slot or failed sync records a pause while the Space stays owned. `resume_completion` requalifies the retained inventory under the original key and returns to Switched at a new serial. A new Done attempt uses that serial.
4. `inspect_completed` reads the Done receipt under the original key. Repeating the same key and original serial returns the historical result after a lost reply, a later Save or another restore in the same Space. The earlier Switched receipt remains available under the same key.

The native check reads the private retention slots and leaves subsequent working changes in place. Earlier profiles keep their own readers and writers. This qualification covers generation zero on the admitted local host.

[Completed API](../../../python/src/yeokcham/restore_completed_store.py) · [SQLite schema](../../../python/src/yeokcham/restore_completed_schema.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

The 10 focused cases passed. They exercised a second Save and restore in the released Space, a moved live root, a substituted descendant with identical bytes, a conflict in an empty generation, a change after sync, a failed sync and direct SQL rejection of a detached event or receipt. Three SIGKILL cases covered the boundary before commit, during SQLite journal sync and after commit before reply. Reopening found the terminal receipt, pins and Space release together or preserved all active ownership for original-key retry. [Store tests](../../../python/tests/test_restore_completed_store.py)

The full regression passed 785 Python tests with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation links, all nine retained control vectors and the ownership probe passed.

The isolated sdist and wheel built successfully. The installed wheel recovered Done after a lost reply, retained the original raw non-UTF-8 symlink and exact safety Save, preserved a later working edit and admitted a new Save. All nine predecessor schema hashes matched.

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
