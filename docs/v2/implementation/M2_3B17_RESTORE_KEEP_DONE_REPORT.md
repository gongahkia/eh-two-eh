# M2.3B.17 Done for Keep current files

Fresh `attached-keep-done-v1` stores can complete a Switched Keep current Recovery. **Done** records final retention under the original key and makes the Space available for a later Save or restore.

1. Call `complete_restore(space, key=..., expected_serial=...)` with the original restore key and current Switched serial. The writer checks the exact confirmed generation, its Switched receipt and the Space metadata. It verifies the earlier checkpoints, action receipts, Recovery evidence and Materialized proof through their pinned objects.
2. The writer surveys the private retained stage and compares its names, native identities, file data and recorded modes with the confirmed inventory. It syncs the retained files and directories, then checks their current identities and metadata again. The two fresh surveys must agree. A user can restore an exact displaced inode to its confirmed name after a pause. Done checks the retained stage independently of later working-tree edits.
3. One SQLite transaction records the fresh retention evidence and the Done event, transfers the operation pins to terminal ownership, and releases the Space. The selected Save remains current and the private stage stays retained. Historical receipts and pins survive later Saves and restores.
4. Missing evidence, changed retained originals or a failed sync pauses Done under the existing owner. `resume_completion` requalifies the same Switched generation and makes a new attempt possible at its new serial. `inspect_completed` and retries with the original input serial return the recorded Done receipt after interruption or later work.

[Done API](../../../python/src/yeokcham/restore_keep_done_store.py) · [SQLite schema](../../../python/src/yeokcham/restore_keep_done_schema.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

The 12 focused cases passed. They covered a later Save and restore, a moved live root, same-bytes inode substitution, a change after sync, a failed sync and a missing earlier-generation pin. Done released the Space after either Save selection with an exhausted allocator. Direct SQL required the exact committed generation and terminal event for release.

Three SIGKILL cases covered interruption before commit, during SQLite journal sync and after commit before reply. Reopening found either the prior active owner or the final retention, terminal pins and release together. Retry under the original key and serial returned the exact result. [Store tests](../../../python/tests/test_restore_keep_done_store.py)

The full regression passed all 843 Python tests in three groups, with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation checks, the nine retained control vectors and the ownership probe passed.

The isolated sdist and wheel built successfully. The installed wheel replayed Done after a generation-two recovery and lost reply, kept the raw retained symlink and earlier evidence, and admitted a later Save parented to the selected recovery Save. A separate installed-wheel run completed a generation-zero restore through Done. All fourteen predecessor schema hashes matched.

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
