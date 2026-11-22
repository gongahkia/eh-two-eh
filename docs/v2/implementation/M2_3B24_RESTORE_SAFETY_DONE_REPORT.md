# M2.3B.24 Done for Restore safety State

Fresh `attached-restore-safety-done-v1` stores can record **Done** and release a Space after **Restore safety State** has Switched.

1. Call `complete_restore(space, key=..., expected_serial=...)` with the original restore key and the Switched serial. The writer verifies the exact Switched receipt, Materialized evidence, and all retained pins under the current owner.
2. The writer verifies the originals in the numbered generation and the earlier private stage, including exact names, native identities and bytes. It syncs both stages and rechecks them for drift. The check uses pinned evidence and leaves live files alone. An empty numbered stage still requires a verified directory and a fresh observation.
3. One SQLite transaction records the two stage bindings and their fresh evidence, transfers the operation pins to completed ownership, records Done, and releases the Space. The selected Save, version, and allocation position stay as they were.
4. `inspect_completed` reads the exact Done receipt even after later Saves or restores. Retrying with the original key and input serial returns that receipt. A retention or sync failure pauses under the same owner. Use `resume_completion` with the pause serial to requalify, then call `complete_restore` with the returned serial.

[Safety Done API](../../../python/src/yeokcham/restore_safety_done_store.py) · [Native retention checks](../../../python/src/yeokcham/restore_safety_done_native.py) · [SQLite schema](../../../python/src/yeokcham/restore_safety_done_schema.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

All 15 focused cases passed. They covered both retained stages, a same-bytes inode substitution and exact original return on either stage, changes after sync, failed sync on either stage, a moved live root, an empty numbered stage, an unavailable pin from an abandoned generation, and a changed Switched Space version. Direct SQL checks required both exact stage bindings and the terminal event. An inserted retention record alone left the Space owned.

Three SIGKILL cuts covered interruption before commit, during SQLite journal sync, and after commit before reply. The installed wheel replayed Done, preserved both retained stages and their raw symlink bytes, and admitted a later Save parented to the selected safety Save. The isolated sdist and wheel built successfully and all twenty-one predecessor schema hashes matched. [Store tests](../../../python/tests/test_restore_safety_done_store.py)

All 949 collected Python tests passed across ten regression groups, with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation links, the nine frozen operation vectors and the ownership probe passed.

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
