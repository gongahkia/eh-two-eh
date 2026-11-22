# M2.3B.20 Apply the first Restore safety State action

Fresh `attached-restore-safety-action-v1` stores can run the first live action in a published, confirmed **Restore safety State** generation.

1. Call `apply_next(space, key=..., expected_serial=...)` with the original restore key and the serial from `publish_safety_stage`. The writer rechecks the numbered stage, live inventory, earlier retained originals, and exact first pre-pair. An empty action list returns the current operation. If the preflight fails, the caller can explicitly pause and refresh the plan while the files stay in place.
2. A short SQLite transaction records authority for the exact first action before any live move. The writer checks the qualified live parent and numbered stage again, applies the bounded install, exchange, or retain action, and syncs both parents. An exchange retains the live original in the same numbered slot that held the replacement. A retain-only action moves the original into its empty slot.
3. The writer verifies the post-pair, including the native identities and bytes on both sides, and checks the surrounding inventories. One SQLite transaction records the generation-scoped proof and acknowledgment. `inspect_safety_pair` reads that historical proof. An interrupted retry uses the same key and input serial. It either applies an exact pre-pair, syncs and acknowledges an already-moved exact post-pair, or returns the existing receipt.
4. An uncertain pair or failed sync after authority is recorded pauses under the same generation. `resume_safety_action` rechecks the exact pair under the pause serial. A subsequent `apply_next` uses the resume serial. A same-bytes replacement in the reserved slot is insufficient. Once authority exists, this milestone keeps the original generation in control because its reserved slot may hold a displaced original.

This milestone stops after ordinal zero. Applying later actions and choosing a different recovery after a move both require qualification of the retained inventory for all affected generations.

[First-action API](../../../python/src/yeokcham/restore_safety_action_store.py) · [Native verification](../../../python/src/yeokcham/restore_safety_action_native.py) · [SQLite schema](../../../python/src/yeokcham/restore_safety_action_schema.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

The 18 focused tests passed. They covered installs, exchanges, retain-only actions, nested paths, empty plans, same-bytes inode substitution, live and private-stage changes, previously retained originals and same-generation resume after a failed sync. Direct SQL checks required authority and a pair row for acknowledgment and kept the generation from being replaced after authority was recorded.

Six SIGKILL cases covered committed move authority before the rename, the rename itself, live-parent sync, interruption before SQLite acknowledgment, interruption during journal sync, and a lost acknowledgment reply. A retry after the physical move acknowledged its exact post-pair without issuing another rename. The installed wheel repeated an interrupted first exchange and kept the displaced original and both raw symlink identities. All seventeen predecessor schema hashes matched. [Store tests](../../../python/tests/test_restore_safety_action_store.py)

All 886 collected Python tests passed across the regression groups and the final focused run, with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation links, the nine frozen operation vectors and the ownership probe passed. The isolated sdist and wheel both built successfully.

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
