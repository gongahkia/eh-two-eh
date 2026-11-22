# M2.3B.9 confirmed restore Applying

The fresh `attached-applying-v1` profile advances a Prepared restore through generation-zero native actions under its original key. It preserves displaced originals by moving their existing inodes into the Plan's reserved private slots. The original safety, baseline and target States remain pinned independently.

## Confirmation and progress

1. Pass a `RestoreConfirmation` containing the exact operation identity, staged Plan identity and nonce to `begin_applying(space, key=..., confirmation=..., expected_serial=...)`. The trusted local caller makes the explicit decision. The writer verifies the Prepared preimage, stage and Space and commits the confirmation and Applying event together before any path move.
2. Call `apply_next(space, key=..., expected_serial=...)` once per action. The writer checks live and private sides against the immutable action, resolves their parents through qualified descriptors, and verifies the scoped bytes, modes and identities. It also verifies the native identity of descendants within a displaced directory. Install and retain use `RENAME_NOREPLACE`. Replace and type conversion use `RENAME_EXCHANGE`, which puts the actual previous live inode into its reserved slot.
3. The writer syncs the verified images, syncs both affected parents and independently reobserves the result. SQLite acknowledges the next ordinal and exact serial only with a verified post-pair. The receipt binds both physical images, the new live observation and two successful parent syncs. The observation and its State are stored as immutable content referenced by the SQLite proof.
4. Inspect progress by the original key with `inspect_application` and retrieve acknowledged receipts with `inspect_pair`. If the process died before acknowledgment and the exact post-pair exists, the same request syncs and records that pair. An already acknowledged request returns its historical receipt.
5. Unverified or unsynced pairs pause under the same owner. `resume_applying` checks the same exact pre- or post-pair and advances the serial without moving paths. A new `apply_next` at that serial can advance the action. When every action is acknowledged, Applying remains the durable phase pending whole-target and retained-original verification for Materialized.

The physical profile is Linux x86-64 on the qualified local noatime Btrfs mount in the recorded boot and mount scope. The workspace lock coordinates Yeokcham writers. External same-user writers can still race a name-based syscall or edit an open inode. No-replace protects occupied destinations. An exchange can move a late foreign substitution into the private slot, so a fresh post-pair check detects the mismatch and pauses with both exchanged entries preserved. Current live observations remain subject to the qualified bounded scan. Confirmation, original keys, exact receipts and retained objects remain durable across the tested process interruptions.

[Applying API](../../../python/src/yeokcham/restore_applying_store.py) · [Native moves](../../../python/src/yeokcham/restore_apply_native.py) · [Controls](../../../python/src/yeokcham/restore_apply_control.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Verification

All 23 focused tests passed. They verified absent-only install, exchange, directory-to-file conversion, move-to-retention, exact original inodes and bytes, ordered immutable SQLite receipts, late namespace substitution, and a write through an old descriptor after exchange. Nine SIGKILL cases covered the confirmation reply, before rename, immediately after each of the three move primitives, after each parent sync, during SQLite journal sync, and after acknowledgment commit. An injected parent sync failure left a durable pause and later acknowledged the existing post-pair without another exchange. [Control tests](../../../python/tests/test_restore_apply_control.py) · [Applying and recovery tests](../../../python/tests/test_restore_applying_store.py)

The full regression passed 741 Python tests with zero failures, errors or skips. Hypothesis passed 553 examples across 17 properties. Ruff lint and formatting, strict mypy, documentation links, all nine retained control vectors and the ownership probe passed.

An isolated sdist and wheel built successfully. The installed wheel checked strict profile admission and recovered exchanged regular-file and symlink originals after SIGKILL with no second rename. The retained symlink kept its original inode and raw non-UTF-8 target bytes. All six predecessor schema hashes matched the starting commit. All 641 original tracked modes, 633 original tracked files and all 25 ignored file hashes matched.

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
