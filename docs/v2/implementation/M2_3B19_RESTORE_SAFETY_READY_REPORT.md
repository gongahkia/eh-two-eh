# M2.3B.19 Publish the verified Restore safety State stage

Fresh `attached-restore-safety-ready-v1` stores can publish the private stage of a confirmed **Restore safety State** plan and reserve a recovery Save before any live files move.

1. Call `publish_safety_stage(space, key=..., expected_serial=...)` with the original restore key and the serial returned by `begin_recovery`. The writer verifies the exact confirmed plan, its pinned live and retained observations, and its private stage. It publishes the candidate under the generation number with a rename that refuses to replace an occupied name.
2. The writer verifies and syncs the numbered stage and rechecks the live preimages and retained observations. If the process stopped after the rename, retry verifies and syncs the same numbered stage before advancing. Ambiguous placement, changed work, or substituted entries leave the Space under the original owner. The caller can explicitly pause and prepare another plan if the preimages changed.
3. One SQLite transaction records the publication receipt and its Recovery event. If the captured source differs from both the original pre-restore Save and the original safety State, the transaction also reserves the next Save sequence and advances the allocator. The reservation binds the captured State and the original pre-restore Save as parent. The Save history, cursor, and version stay as they were.
4. `inspect_safety_ready` and retries with the original key and confirmation serial return the exact historical receipt. A later generation retains earlier numbered stages and pins. A committed reservation stays consumed when a different recovery choice supersedes it.

The boundary ends before live filesystem actions. A later executor must independently verify the numbered stage and live pre-pairs under the same generation before issuing any move.

[Stage publication API](../../../python/src/yeokcham/restore_safety_ready_store.py) · [SQLite schema](../../../python/src/yeokcham/restore_safety_ready_schema.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

All 14 focused cases passed. They covered exact stage inodes and live preimages, both existing State matches, the last available sequence, a changed live State after rename, an occupied numbered slot, a same-bytes substitution, and later Keep current recovery following two consumed reservations. Direct SQL checks tied the exact reservation and allocator advance to a publication receipt and its event.

Four SIGKILL cases covered the gap between rename and parent sync, interruption before SQLite commit, interruption during journal sync, and a lost reply after commit. Retry under the original key and serial kept the same numbered stage and consumed one sequence. The live and previously displaced files kept their bytes and native identities. [Store tests](../../../python/tests/test_restore_safety_ready_store.py)

All 868 Python tests passed across five regression groups, with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation links, the nine frozen operation vectors and the ownership probe passed.

The isolated sdist and wheel built successfully. The installed wheel replayed the publication and reservation after a lost reply and preserved the live files, retained bytes and stage inodes. All sixteen predecessor schema hashes matched.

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
