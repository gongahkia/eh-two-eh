# M2.3B.27 Plan a copy-out to a new destination

Fresh `attached-copy-out-plan-v1` stores can record a durable Plan for an exact retained Save. The Plan binds the repository, Space, Save occurrence, State, raw destination leaf, native parent ancestry and private store identity. It records the source attachment claim and seal when active. The Save can come from a Space awaiting attachment or from a Space whose live files have changed.

1. Call `CopyOutPlanStore.plan_copy_out(target, target_state=..., destination=..., key=...)` with the exact Save and State. Use an absolute `Path` or raw bytes naming a child of an existing writable parent in the qualified local Linux/Btrfs scope below `/home`.
2. The writer checks the parent through native directory descriptors and refuses existing destination entries, including an empty directory, with `DestinationExists`. Its scope checks cover symlink or mount substitution, the private repository, and recorded attachment and provisioning roots. It verifies the whole retained State, including the bytes needed for materialization, and rechecks absence and parent identity after verification.
3. One SQLite transaction records the immutable Plan and its target pin. The Plan records the observed absence. Source work can continue independently. A later executor must requalify the binding and acquire the name with the contract's exclusive publication operation.
4. Retry with the original key in the same Space and the same Save, State, and destination. An exact retry returns the historical Plan even after the source advances or an unrelated file occupies the destination. A changed request or an identical Plan submitted under a second key is refused. `CopyOutPlanReader.inspect_copy_out_plan(space, key)` reads the same record.

[Copy-out Plan API](../../../python/src/yeokcham/copy_out_plan_store.py) · [Canonical Plan](../../../python/src/yeokcham/copy_out_plan.py) · [Destination ownership contract](../D4_BLOCKER_RESOLUTION.md#8-cross-store-destination-ownership-contract)

## Qualification

The focused cases check canonical bytes, exact Save occurrences and their pins, raw path bytes, the occupied-folder refusal, target closure and reserved names, protected roots, an arriving empty directory, and parent substitution during verification. The process test kills the writer during SQLite journal sync and after COMMIT before reply. Two concurrent retries converge on the one durable Plan. Independent SQL checks cover immutable rows, exact Save and attachment references, and the absence of an active restore owner. [Plan vectors](../../../python/tests/test_copy_out_plan.py) · [Store tests](../../../python/tests/test_copy_out_plan_store.py)

All 28 focused cases and all 985 predecessor regression cases passed. Six cases passed against the installed wheel. The sdist and wheel built successfully, and all 24 predecessor schema hashes matched. Ruff, strict mypy, documentation links, the frozen operation vectors and the ownership probe passed.

The host used Linux x86-64 noatime Btrfs, CPython 3.14.8 and SQLite 3.54.0. Keep temporary paths outside the checkout and short enough for the regression suite's Unix sockets.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
"$TEST_PYTHON" -m pytest -p no:cacheprovider python/tests \
  --basetemp="$BTRFS_FIXTURES/full"
ruff check --no-cache python/src python/tests
ruff format --check --no-cache python/src python/tests
mypy --strict --cache-dir "$SCRATCH/mypy" python/src
make docs-check
git diff --check
```
