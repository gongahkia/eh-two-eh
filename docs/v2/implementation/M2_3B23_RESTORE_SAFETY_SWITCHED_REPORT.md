# M2.3B.23 Switched for Restore safety State

Fresh `attached-restore-safety-switched-v1` stores can record **Switched** for a Materialized **Restore safety State** generation.

1. Call `commit_restore(space, key=..., expected_serial=...)` with the original restore key and the Materialized serial. The writer verifies the exact generation, complete pair references, pinned States and retained closure, and current Space metadata. Working-tree edits after Materialized stay private.
2. One SQLite transaction publishes any reserved safety and recovery Saves, selects the intended safety Save, advances the Space version once, and records the Switched receipt and event. If the safety State already matches the original pre-restore Save, the writer selects that exact occurrence. Both reserved Saves use the original pre-restore Save as their parent and the recovery Save retains the observed source of the confirmed generation.
3. Switched consumes the reservations already recorded by Prepared and stage publication. The allocator position stays as it was, including when exhausted. An earlier generation's abandoned reservation stays consumed. The Space remains owned.
4. `inspect_committed` reads the receipt, including the selected Save and any Saves published by the transaction. Retrying with the original key and input serial replays that receipt. Unavailable evidence or changed Space metadata pauses under the same owner. `resume_commit` rechecks the same proof at the pause serial, then `commit_restore` accepts the returned serial.

The boundary ends at Switched. Done will verify and record final physical retention and release the Space.

[Safety Switched API](../../../python/src/yeokcham/restore_safety_switched_store.py) · [SQLite schema](../../../python/src/yeokcham/restore_safety_switched_schema.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

All 12 focused cases passed. They covered all four reservation combinations, duplicate equal-State Save occurrences, an exhausted allocator, a burned older reservation, a moved live tree and earlier private stage after Materialized, missing evidence, and changed Space metadata. Direct SQL checks required the original key, exact Materialized proof and reservation, the intended cursor, and the matching event. The transaction rolled back both Saves and the cursor when the event was absent.

Three SIGKILL cuts covered interruption before commit, during SQLite journal sync, and after commit before reply. Retry returned the same receipt with exactly two published Saves for the two-reservation case. The installed wheel replayed Switched and preserved both retained stages, their raw symlink bytes, and the exact selected cursor. The isolated sdist and wheel built successfully and all twenty predecessor schema hashes matched. [Store tests](../../../python/tests/test_restore_safety_switched_store.py)

All 934 collected Python tests passed across nine regression groups, with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation links, the nine frozen operation vectors and the ownership probe passed.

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
