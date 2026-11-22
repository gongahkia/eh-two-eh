# M2.3B.15 Keep current files

Fresh `attached-keep-current-v1` stores record the confirmed current State at Materialized. **Keep current files** uses the original restore key, Space owner and confirmed Recovery generation.

1. Prepare and confirm the exact Recovery intent under the current pause. Call `keep_current_files(space, key=..., expected_serial=...)` with the admitted Recovery serial. `materialize_restore` also routes that serial to Keep current files.
2. The writer checks the Space and pinned evidence, including prior action receipts. It surveys the complete live tree and earlier private stage, syncs their files and directories, and surveys both again. It checks that the live State and earlier retained originals match the confirmed intent.
3. One SQLite transaction records the zero-action Materialized proof and progress event. The proof binds the Recovery generation, intent digest and fresh Observation, with an empty list of action-pair digests. All earlier retention stays under the original owner. File placement and Save history stay in place. The Space stays owned for the subsequent history publication and release steps.
4. Failed verification records a pause under the same owner. `resume_keep_current` requalifies an unchanged intent after a recoverable failure. Work that changed after confirmation can be captured in a new Recovery generation, which requires its own confirmation.
5. `inspect_materialized` and retries with the original key and serial read the historical proof, including after later workspace edits. `verify_materialized` checks those files again when a caller needs current evidence.

[Keep current API](../../../python/src/yeokcham/restore_keep_current_store.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

The 10 focused cases passed. They checked the exact confirmation, inode preservation, an empty action list, retained edits, the original application receipt, and operation without a generation-zero Applying receipt. A live or retained change after sync produced a pause. A sync error required the same generation to be requalified. SQL checks required the exact confirmed generation and the corresponding Materialized event.

Three SIGKILL cases covered the boundary before commit, during SQLite journal sync and after commit before reply. Reopening recovered either the confirmed Recovery or its exact Materialized proof under the same owner. All twelve predecessor schema hashes matched. [Store tests](../../../python/tests/test_restore_keep_current_store.py)

The full regression passed all 819 Python tests in three groups, with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation checks, the nine retained control vectors and the ownership probe passed.

The isolated sdist and wheel built successfully. The installed wheel replayed the proof after a lost reply, kept the original inodes and retained symlink, and preserved an edit made after Materialized. A separate installed-wheel run completed an original generation-zero restore through Done in the new profile.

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
