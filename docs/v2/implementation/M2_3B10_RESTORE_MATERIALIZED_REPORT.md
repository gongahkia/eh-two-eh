# M2.3B.10 verified restore Materialized

The fresh `attached-materialized-v1` profile advances a fully acknowledged generation-zero restore through Materialized. The transition commits a proof of the full target State and the actual displaced originals in their reserved private slots.

## Verification and replay

1. Call `materialize_restore(space, key=..., expected_serial=...)` with the original key and latest Applying serial. Every action must have its exact acknowledged post-pair at the correct ordinal and serial. The adapter checks those proof bytes and the referenced State closures. SQLite requires the original Plan, exact target, Space reservation and complete pair references in the same commit as Materialized.
2. The verifier observes the entire attached Space and compares its canonical State with the selected target. It independently checks the installed images and parent identities named by the Plan. A zero-action Plan gets the same whole-Space observation and empty private generation check.
3. The verifier surveys the exact private generation and checks each displaced original's bytes, canonical mode, inode and descendant identities. The reserved slot inventory is exhaustive, including the absence of consumed install slots and other unexpected names. It syncs the live and retained images and their directories, then resamples the target and rechecks the retained inventory before it records proof.
4. The immutable receipt binds the fresh Observation and acknowledged pair digests in ordinal order. Its SQLite row also pins the canonical State of the retained slots under the original owner. `inspect_materialized` reads the receipt, and `verify_materialized` independently checks the current target and slots. Retrying the original serial after a committed transition returns the same historical proof, including after later live edits.
5. A failed final verification pauses Applying with its owner, proof history and files preserved. `resume_materialization` requalifies the same complete result and returns to Applying. A new Materialized attempt uses the resulting serial.

The reports describe a verified interval on the qualified Linux x86-64 local noatime Btrfs mount in the recorded boot and mount scope. External writers can make later changes, which fresh verification reports independently of the historical receipt. Materialized owns evidence only. Cursor selection, safety Save publication and terminal retention are later phases.

[Materialized API](../../../python/src/yeokcham/restore_materialized_store.py) · [Native verifier](../../../python/src/yeokcham/restore_materialized_native.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

All 24 focused tests passed. They checked complete and missing acknowledgments, extra or changed live files, same-byte inode substitutions, missing and substituted retained originals and descendants, foreign private contents, and an empty Plan. Late edits after syncing and an injected retained-file sync failure blocked Materialized with the files preserved. Raw SQL refused an unbacked Materialized event, a mismatched pair reference, and verification pause before full acknowledgment coverage. A missing historical State closure paused and resumed under the original key once the exact object was readable again. [Control tests](../../../python/tests/test_restore_materialized_control.py) · [Phase and recovery tests](../../../python/tests/test_restore_materialized_store.py)

The full regression passed 765 Python tests with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation links, all nine retained control vectors and the ownership probe passed.

Three SIGKILL cases covered the completed native sync, SQLite journal sync, and the successful SQLite commit before reply. The installed wheel repeated interrupted verification, checked exact historical replay, and independently verified a retained symlink's original inode and raw non-UTF-8 target. A later slot relocation blocked fresh verification while the receipt and retained State stayed readable. The isolated sdist and wheel built successfully. The seven predecessor schema hashes matched, along with 641 original tracked files, all 648 tracked modes and all 25 ignored files.

Run on the admitted CPython 3.14.8 and SQLite 3.54.0 profile with `SCRATCH` outside the checkout on the qualified mount.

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
