# M2.3B.21 Apply the remaining Restore safety State moves

Fresh `attached-restore-safety-moves-v1` stores can advance a published **Restore safety State** generation through every confirmed action in order.

1. Call `apply_next(space, key=..., expected_serial=...)` with the original restore key and the serial from stage publication, the last acknowledgment, or a resume. Each call handles one action. The confirmed action count and immutable acknowledgments identify the next ordinal.
2. Before a later move, the writer verifies the latest acknowledged live State and numbered stage inventory. Together they cover every earlier installed image and retained original, including names, bytes and native identities. The stage inventory also records raw permissions and timestamps. The writer rechecks the earlier private stage and verifies the current action's exact pre-pair or interrupted post-pair. It checks the numbered inventory again just before a later rename.
3. After verifying both parents were synced and both sides match the post-pair, one transaction records the acknowledgment and pins its live and numbered-stage evidence. An interrupted retry acknowledges an exact post-pair without repeating the rename. A recorded outcome replays by the original key and input serial even after later actions. `inspect_safety_pair` accepts the generation and ordinal for historical inspection.
4. A changed earlier image, retained original, or current pre-pair pauses the same generation and leaves the Space owned. A failed sync can resume using `resume_safety_action` and the pause serial. A complete action list returns the current operation on a later `apply_next` call.

The milestone ends at the last action acknowledgment. Materialized still requires an independent check of the complete safety State and retained originals. The existing observation limits apply to intermediate States and stages.

[Ordered moves API](../../../python/src/yeokcham/restore_safety_moves_store.py) · [Native checks](../../../python/src/yeokcham/restore_safety_action_native.py) · [SQLite schema](../../../python/src/yeokcham/restore_safety_moves_schema.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

The 16 focused cases passed. They covered four ordered actions through the exact safety State, successive moves under the same parent, retained inode substitution and byte or permission changes, earlier live substitutions, changed pending slots, and drift immediately before a later rename. SQL checks refused skipped or repeated ordinals and required the corresponding acknowledgment event. Resume after a sync failure acknowledged the same action and continued in order.

Six SIGKILL cuts interrupted a later action before the rename, after the rename, after parent sync, before SQLite commit, during journal sync, and after commit before reply. Retry preserved the earlier installed and retained inodes and returned one receipt per ordinal. The installed wheel replayed a later retain-only move after interruption, including the earlier raw symlink and retained file. The isolated sdist and wheel built successfully and all eighteen predecessor schema hashes matched. [Store tests](../../../python/tests/test_restore_safety_moves_store.py)

All 902 collected Python tests passed across seven regression groups, with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation links, the nine frozen operation vectors and the ownership probe passed.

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
