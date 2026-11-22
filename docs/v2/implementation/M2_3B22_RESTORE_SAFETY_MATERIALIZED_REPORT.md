# M2.3B.22 Verify Materialized for Restore safety State

Fresh `attached-restore-safety-materialized-v1` stores can record **Materialized** for a complete **Restore safety State** generation.

1. Call `materialize_restore(space, key=..., expected_serial=...)` with the original restore key and the last acknowledgment serial. An empty plan uses its publication serial and still requires a fresh survey. After a verification pause, use `resume_materialization` with the pause serial and retry verification at the returned serial.
2. The writer checks the published action count, the exact ordered acknowledgment interval and every acknowledged post-pair. It verifies the pinned live and stage evidence for each ordinal, including intermediate States, and checks that the evidence describes the confirmed move from the preceding inventories.
3. The writer surveys the full live safety State and checks its native identities and ancestry. It verifies the same originals, bytes, permissions and exact membership in the numbered slots, along with the retained inventory from the earlier private stage. It syncs the files and directories and rechecks the inventories for change.
4. One SQLite transaction records Materialized, its live observation, the pinned numbered retained State and the exact pair references. The Space stays owned. A verification failure pauses the same generation. Retrying with the original key and input serial returns the recorded result. `inspect_materialized` reads the historical proof and `verify_materialized` performs a fresh check.

The boundary ends at Materialized. Save publication, cursor selection and release belong to later steps.

[Safety Materialized API](../../../python/src/yeokcham/restore_safety_materialized_store.py) · [Native verification](../../../python/src/yeokcham/restore_safety_materialized_native.py) · [SQLite schema](../../../python/src/yeokcham/restore_safety_materialized_schema.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

All 20 focused cases passed. They covered incomplete acknowledgment coverage, zero-action verification, a full four-action generation, missing early evidence, same-bytes inode substitution on either side, raw permission drift, unexpected numbered and earlier-stage entries, changes after sync, and a failed retained-file sync. Requalification accepted the exact original inode when it was returned to its slot. SQL checks required complete pair coverage, exact ordinal and digest references and the matching operation event.

Four SIGKILL cuts covered interruption after native sync, before metadata commit, at SQLite journal sync and after commit before reply. The installed wheel replayed a lost reply, verified both retained stages and preserved their original inodes and raw symlink bytes. The isolated sdist and wheel built successfully and all nineteen predecessor schema hashes matched. [Store tests](../../../python/tests/test_restore_safety_materialized_store.py)

All 922 collected Python tests passed across eight regression groups, with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation links, the nine frozen operation vectors and the ownership probe passed.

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
