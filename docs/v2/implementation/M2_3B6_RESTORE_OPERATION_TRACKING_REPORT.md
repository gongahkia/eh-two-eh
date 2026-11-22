# M2.3B.6 restore operation tracking and recovery inspection

The fresh `attached-operation-tracking-v1` profile tracks restore work from its original Plan key through pending preparation, pause and retry. The operation ID and event serials survive process death in the same SQLite database as the immutable Plan intent. This is preparation tracking. The executable M2.3A lifecycle still requires verified attached observation, a safety State and staged actions.

## Durable behavior

- `start_operation(space, key=...)` binds a fresh operation identity to the existing Plan intent and commits its initial `pending-preparation` event at serial zero. Repeating start returns that historical event. SQLite requires both the owner and its first event in the same commit.
- `pause_operation` appends a requested pause. `retry_operation` checks the original Space preimage, exact attachment placement, and complete source and target State closures. If the check passes it records pending preparation again. A changed Space, unavailable attachment, missing State, corrupt State, or unverified State read records a typed pause. The original operation, Plan and Save roots remain retained.
- Pause and retry use the original key and the caller's expected previous serial. Replaying a committed command at that serial returns its historical event even after subsequent progress. A different command at the same serial or a serial that has yet to be reached returns `Stale`. For a new attempt after resolving a blocker, use the latest serial.
- `inspect_operation` reads the latest durable event and `operation_history` exposes bounded, ordered history. `inspect_recovery` also checks current blockers independently. It holds no SQLite transaction while checking native placement or reading State objects. The result reflects the sampled inputs and grants no execution authority.
- The SQL schema enforces append-only contiguous progress and an immutable one-to-one association with the exact Plan. Multiple preparation intents can coexist. Ordinary Saves still work in this phase and can stale earlier intent. The one-active-execution rule begins at the separately qualified Prepared boundary.

The former attachment and Plan-intent profiles retain their exact FORMAT and schema. Initialize the new profile in a fresh store. Working files remain untouched by tracking, pause, retry and inspection. Existing historical Saves remain readable after placement changes.

[Operation API](../../../python/src/yeokcham/restore_operation_store.py) · [Progress types](../../../python/src/yeokcham/restore_operation_progress.py) · [Schema](../../../python/src/yeokcham/restore_operation_schema.py) · [Executable lifecycle](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Verification

The initial RED cases failed on the missing progress model and store. Two additional RED cases exposed raw and wrapped State-read I/O errors escaping retry without recording a pause. They now record `state-unverified` and can be retried under the original key when reading becomes possible.

All 23 focused cases passed. An actual process kill during SQLite journal sync left the earlier pause available after recovery. A lost response after a successful retry and two concurrent replays returned a single retained retry event. Other cases checked SQL immutability and serial continuity, fresh-profile refusal, bounded history and recovery after moving a root or making a retained object temporarily unavailable. The installed wheel smoke test independently exercised original-key inspection, pause and historical replay. [Operation tests](../../../python/tests/test_restore_operation_store.py) · [Progress tests](../../../python/tests/test_restore_operation_progress.py)

The full regression passed 689 tests with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. All nine retained control vectors and the ownership probe passed. Ruff lint and formatting, strict mypy, documentation links, whitespace checks, and isolated sdist and wheel builds passed. The earlier detached, attachment and Plan DDL hashes matched. All 622 original tracked modes and 620 original tracked file hashes matched. The two scoped edits were the handoff and a transaction label. The ignored-file inventory and hashes matched.

Run with the admitted Linux x86-64, CPython 3.14.8 and SQLite 3.54.0 profile. Set `SCRATCH` to a disposable external path on the qualified noatime Btrfs mount.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
"$TEST_PYTHON" -m pytest -p no:cacheprovider python/tests \
  --basetemp="$SCRATCH/full" --hypothesis-show-statistics --junitxml="$SCRATCH/full.xml"
ruff check --no-cache python/src python/tests
ruff format --check --no-cache python/src python/tests
mypy --strict --cache-dir "$SCRATCH/mypy" python/src
make docs-check
git diff --check
```

## Continuation

Use verified attached observation to capture a safety State and qualify private stage and displaced-file ownership. The next storage boundary must retain those roots and exact native bindings before an operation can enter Prepared. Physical restore, later executable phases, and existing-store migration remain gated. [Retention contract](M2_3A_OPERATION_CONTRACT.md#pin-accounting-and-historical-cursor)
