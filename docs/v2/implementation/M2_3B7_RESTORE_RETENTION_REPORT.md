# M2.3B.7 restore State retention

The fresh `attached-retention-v1` profile retains three exact States for a restore operation. The target is the selected Save, the baseline is the Save recorded by the original Plan, and the working State contains the current in-scope files read from the attached Space. Recovery can inspect any committed checkpoint and read each State from verified content objects after the working directory moves.

## Capture and replay

- `retain_state(space, key=..., capture_key=..., expected_serial=...)` uses the original restore key to resolve the operation and uses the capture key to identify one checkpoint. A fresh capture requires the latest operation serial. A repeated key and serial returns the original receipt, including after pause, retry, Space cursor movement or loss of attachment placement. Changing the serial for a used capture key returns `RequestMismatch`.
- The writer verifies the complete baseline and target closures. It observes the attached root through the existing bounded, read-only two-pass scan, checking the recorded root, parent and staging bindings, marker bytes and native identities. The scanner excludes the authenticated root marker and applies the existing content scope and limits, including exclusion of root `.git` and refusal of other managed metadata. It records file contents, executable modes and symlink target bytes in a canonical State.
- The writer publishes and verifies the working closure in the content-addressed object store before appending the three roots to SQLite. The same database owns the original Plan, the operation and its progress. SQL requires the original operation, exact Plan roots and current event serial at insert. Checkpoints are immutable and remain retained across later captures. An interrupted capture may leave published objects without a checkpoint. This profile has no automatic reclamation.
- A checkpoint records the verified sample interval's contents. It may preserve newer working bytes even when an ordinary Save has staled the original Plan. Recovery inspection still reports the stale Plan. The checkpoint leaves the operation phase, Save history, cursor and live files untouched.

`inspect_retention` and `retention_history` read checkpoint metadata. History is paged in raw capture-key order. `read_retained_state` verifies the selected closure and returns content within the caller's byte bound. `displaced_paths` compares a checkpoint's working State to its target and lists working paths that would change or disappear, including descendants of removed directories. The corresponding bytes remain available under the working State. These checks require no physical access to the original worktree.

This qualifies byte retention before executable preparation. A future native executor still needs verified private stage slots and custody of actual filesystem originals before it can enter Prepared. Existing store profiles continue to use their exact FORMAT and schema.

[Retention API](../../../python/src/yeokcham/restore_retention_store.py) · [Retention schema](../../../python/src/yeokcham/restore_retention_schema.py) · [Attached observer](../../../python/src/yeokcham/attached_observation.py) · [Executable ownership contract](M2_3A_OPERATION_CONTRACT.md#pin-accounting-and-historical-cursor)

## Verification

Focused verification passed 58 observation cases and seven retention cases. Process kills at SQLite journal sync and after commit before the reply checked that reopening found the expected checkpoint for the original keys. Readback compared target, baseline, and multiple samples of unsaved work after interruption or attachment relocation. Additional cases checked marker substitution, missing content or placement, SQL immutability, and a checkpoint under a stale Plan. [Observation tests](../../../python/tests/test_attached_observation.py) · [Retention tests](../../../python/tests/test_restore_retention_store.py)

The full suite passed 700 Python tests with zero failures, errors or skips, including 553 Hypothesis examples across 17 properties. Ruff lint and formatting, strict mypy, documentation links, all nine retained control vectors, and the ownership probe passed. An isolated sdist and wheel built successfully. The installed wheel verified historical replay, both working checkpoints and displaced bytes after the attachment moved. The four predecessor v2 schema hashes matched the starting commit. All 628 original tracked modes and 624 original tracked hashes matched. The four tracked edits cover attachment verification, observation, the transaction label and the local handoff. All 25 ignored file hashes matched.

Run on the admitted Linux x86-64, CPython 3.14.8 and SQLite 3.54.0 profile. Set `SCRATCH` to a disposable external path on the qualified noatime Btrfs mount.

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
