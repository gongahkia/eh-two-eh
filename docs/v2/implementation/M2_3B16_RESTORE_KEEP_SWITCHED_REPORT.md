# M2.3B.16 Switched for Keep current files

Fresh `attached-keep-switched-v1` stores can publish a Materialized Keep current result. **Switched** is the receipt for the exact selected Save under the original restore key.

1. Call `commit_restore(space, key=..., expected_serial=...)` with the original key and Materialized serial. The writer checks the confirmed generation, zero-action proof, retained object references and expected Space metadata. This step reads the recorded evidence. Later working-tree edits stay private and untouched.
2. If the State equals that of the pre-restore Save, Yeokcham selects that exact Save. The comparison uses only the pre-restore Save. When the States differ, Yeokcham reserves the next available sequence, publishes a recovery Save for the verified State, and selects it.
3. One SQLite transaction publishes any reserved safety Save, consumes any recovery reservation, selects the result, increments the Space version once, and records the original-key receipt and event. Published safety and recovery Saves both have the pre-restore Save as their parent. They retain distinct origins even when their contents match.
4. Unavailable evidence or a stale Space can pause publication without consuming a recovery sequence. `resume_commit` requalifies the same Materialized proof. `inspect_committed` and lost-reply retries with the original key and serial return the same receipt.

The Space remains owned after Switched. Keep current retention and release follow at Done. [Switched API](../../../python/src/yeokcham/restore_keep_switched_store.py) · [SQLite schema](../../../python/src/yeokcham/restore_keep_switched_schema.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

The 12 focused cases passed. They covered exact Save selection among equal States, independent safety and recovery origins, missing pinned evidence, and the last allocatable sequence. Direct SQL rejected detached events, Saves without the matching result, and invalid reservation and State choices. A result without its event rolled back both Saves, the cursor and the allocator.

Three SIGKILL cases exercised the boundary before commit, during SQLite journal sync and after commit before reply. Reopening found either unchanged history and cursor or the complete switch. Retrying returned the exact receipt and preserved later working edits. [Store tests](../../../python/tests/test_restore_keep_switched_store.py)

The full regression passed all 831 Python tests in three groups, with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation checks, the nine retained control vectors and the ownership probe passed.

The isolated sdist and wheel built successfully. The installed wheel published and replayed a generation-two recovery Save after a lost reply, preserved later edits, and read the original raw symlink from the safety Save. A separate installed-wheel run completed a generation-zero restore through Done. All thirteen predecessor schema hashes matched.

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
