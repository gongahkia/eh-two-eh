# M2.3B.28 Verify a private copy-out stage

Fresh `attached-copy-out-staged-v1` stores can build and seal a complete private copy of an exact retained Save. Staging keeps the destination and live source files outside the write scope.

1. Call `CopyOutStageStore.stage_copy_out(space, key=..., plan=...)` with the source Space, original copy-out key and exact Plan ID. A new build rechecks the destination's absence and native parent and verifies the complete pinned State.
2. SQLite records a stable operation ID for the Plan and a fresh token for this build attempt before the writer creates its exclusive private directory under `staging/copy-out/`. The writer builds directories, exact file bytes, recorded executable modes and raw symlink targets from the retained Save.
3. The writer records the role-zero DestinationClaim-v1 locator at `.yeokcham-v2/claim.cbor`. It verifies the locator bytes, permissions and native identities separately from the user tree. The complete tree must reproduce the exact State. The writer syncs the files, locator and directories, then samples the tree again. One SQLite transaction seals that attempt with the verified native binding and inventory digest.
4. Retrying the original Plan and key rechecks and returns the same sealed stage. An interruption before the seal leaves its attempt private and recorded. A retry uses a fresh private slot under the same operation ID. `CopyOutStageReader.inspect_copy_out_stage(space, key)` reads the historical receipt. The private stage remains available if another writer creates the destination after staging starts.

Preparation for publication and exclusive acquisition of the destination are later transitions. The eventual publisher must use the recorded native binding, verify the stage again and acquire the still-absent destination through the contract's no-replace operation.

[Staging API](../../../python/src/yeokcham/copy_out_stage_store.py) · [Native verification](../../../python/src/yeokcham/copy_out_stage_native.py) · [Destination ownership contract](../D4_BLOCKER_RESOLUTION.md#8-cross-store-destination-ownership-contract)

## Qualification

The focused cases use raw filesystem and independent SQLite checks. They cover a complete tree with chunked bytes, raw names, executability and symlinks, an empty Save, exact locator bytes, an occupied destination, a foreign private slot, drift before sealing and on replay, and a locator sync failure. Process interruptions after a partial write, after sync, during SQLite journal sync and after COMMIT exercise both fresh attempts and exact replay. Concurrent retries converge on one seal. [Locator vectors](../../../python/tests/test_copy_out_stage_control.py) · [Stage tests](../../../python/tests/test_copy_out_stage_store.py)

All 26 focused cases and 1,014 regression cases passed. The sdist and wheel built successfully, and seven tests passed against the installed wheel. All 25 predecessor schema hashes matched. Ruff lint and formatting, strict mypy, documentation links, frozen operation vectors and the ownership probe passed.

Use an admitted Linux x86-64 noatime Btrfs host and qualified interpreter. This run used CPython 3.14.8 and SQLite 3.54.0. Keep temporary paths outside the checkout and short enough for the regression suite's Unix sockets.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
"$TEST_PYTHON" -m pytest -p no:cacheprovider python/tests \
  --basetemp="$BTRFS_FIXTURES/full"
ruff check --no-cache python/src python/tests
ruff format --check --no-cache python/src python/tests
mypy --strict --cache-dir="$SCRATCH/mypy" python/src
make docs-check
git diff --check
```
