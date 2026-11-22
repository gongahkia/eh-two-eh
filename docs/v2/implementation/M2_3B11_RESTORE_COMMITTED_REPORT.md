# M2.3B.11 Switched restore result

**Switched** is the user-facing label for the `Committed` phase in fresh `attached-committed-v1` stores. The selected Save becomes current when the restore result is durable. **Done** is the label for the later `Completed` phase, which records terminal retention ownership.

## Publication and replay

1. Call `commit_restore(space, key=..., expected_serial=...)` with the original restore key and current Materialized serial. The writer checks the exact Plan, Materialized proof, covered post-pairs, pinned States and Space preimage.
2. One SQLite transaction publishes any reserved safety Save, selects the exact existing target Save, increments the Space version once and records the original-key result and Committed event. The safety Save uses the reserved sequence, the pre-restore Save as its parent and the pinned original working State. It appears in ordinary history and opens through the usual Save reader. Its origin is the owning restore reservation. Ordinary Saves retain their own request origins.
3. `inspect_committed` reads the historical receipt, including the selected Save, any safety Save and the resulting Space version. Retrying with the original key and serial returns the same receipt after a lost reply. The receipt exposes `Switched` as its label.
4. An unavailable proof or stale Space preimage can pause publication. `resume_commit` requalifies the original Materialized proof and Space preimage, then returns to Materialized at a new serial.

The switch is a metadata transaction based on the historical Materialized proof. Later live edits remain private working data. The active restore and its pins carry forward to the terminal retention phase. Each earlier store profile uses its existing reader and writer.

[Committed API](../../../python/src/yeokcham/restore_committed_store.py) · [SQLite schema](../../../python/src/yeokcham/restore_committed_schema.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

All 10 focused tests passed. They checked publication with a reserved safety Save, a switch between distinct equal-State Saves with an empty Plan, an exhausted allocator, an ordinary Save using the same opaque key, missing pinned evidence, a stale Space version and immutable SQL result ownership. Three SIGKILL cases exercised the transaction before commit, during SQLite journal sync and after commit before reply. Reopening found the complete pre-switch or post-switch history, and retry returned exactly one switch. [Store tests](../../../python/tests/test_restore_committed_store.py) · [Schema test](../../../python/tests/test_restore_committed_schema.py)

The full regression passed 775 Python tests with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation links, all nine retained control vectors and the ownership probe passed.

The isolated sdist and wheel built successfully. The installed wheel recovered a lost reply, read the exact safety Save and its raw non-UTF-8 symlink target through ordinary history, and preserved a later working edit. The eight predecessor schema hashes matched, along with 648 original tracked files, all 655 tracked modes and all 25 ignored files.

Run on the admitted Linux x86-64 noatime Btrfs, CPython 3.14.8 and SQLite 3.54.0 profile with `SCRATCH` outside the checkout.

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
