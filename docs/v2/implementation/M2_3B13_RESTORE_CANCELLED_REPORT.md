# M2.3B.13 Cancel restore

**Cancel restore** gives someone a way to release a Space while its restore is Prepared. **Cancelled** is the terminal receipt in fresh `attached-cancelled-v1` stores.

## Cancellation and retry

1. Call `cancel_restore(space, key=..., expected_serial=...)` with the original restore key and current Prepared serial. Under the Space writer lock, the writer verifies the exact Save cursor and reservation, reads the pinned States, and compares the live preimages and private staging slots with the sealed Plan. The check covers native identities and bytes.
2. One SQLite transaction records the receipt and terminal ownership of the existing stage and object pins, then releases the Space. The cursor and Save history stay in place. Any sequence reserved for a safety Save stays consumed. The next Save uses the next available sequence.
3. Unverifiable Prepared evidence pauses the restore and keeps the Space owned. `resume_cancellation` requalifies the same preimages and returns to Prepared at a new serial. When Applying has already been confirmed, a cancel request records a pause for that phase and keeps ownership. Applying, Materialized and Switched each use their existing resume path. This also covers a move that reached disk before its acknowledgment.
4. `inspect_cancelled` reads the historical terminal receipt. Retrying with the original restore key and input serial returns the same outcome after a lost reply, including a historical pause. The preserved checkpoints and staged Plan remain readable under their original keys.

This qualification covers generation zero on the admitted local host. Earlier store profiles keep their own readers and writers. [Cancellation API](../../../python/src/yeokcham/restore_cancelled_store.py) · [SQLite schema](../../../python/src/yeokcham/restore_cancelled_schema.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

The 13 focused cases passed. They exercised release for a later Save and restore, a retired reservation, an unreserved empty Plan, a same-bytes foreign live file, and a foreign stage entry. The cases also exercised phase-specific pause and resume after confirmed Applying, including a SIGKILL after a native exchange and before its acknowledgment. Direct SQLite checks required both the exact receipt and its terminal event for release.

Three cancellation SIGKILL cases covered the boundary before commit, during SQLite journal sync, and after commit before reply. Reopening recovered either the active owner or the exact cancellation receipt, terminal pins and release together. The original live inode and staged contents survived each case. [Store tests](../../../python/tests/test_restore_cancelled_store.py)

All 798 Python tests passed across two runs. The first process received SIGTERM after 759 passing tests in completed modules. A second run passed all 39 tests in the final three modules. Ruff lint and formatting, strict mypy, documentation links, the nine retained control vectors and the ownership probe passed.

The isolated sdist and wheel built successfully. The installed wheel recovered a lost cancellation reply, kept the original raw symlink and staged target intact, read the retained working State, and admitted a Save at the next sequence. All ten predecessor schema hashes matched.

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
