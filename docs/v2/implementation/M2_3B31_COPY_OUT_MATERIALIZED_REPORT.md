# M2.3B.31 Reverify installed copy-out and record Materialized

Fresh `attached-copy-out-materialized-v1` stores can record **Materialized** after independently reverifying an acknowledged publication. The starting checkout was clean on `main` at `62bf53d5b84d0585a1504a359bff3632a52490e2`. Commit `6a4ecea` adds installed-only native verification; `4b842a6` adds the writer, reader, schema and qualification cases. This tranche stops before the final copy-out result, retention transfer and locator cleanup.

## Transition and inspection

1. Obtain the existing Plan, sealed stage, Prepared, Applying and publication acknowledgment on `CopyOutMaterializedStore`. Call `materialize_copy_out(space, key=..., plan=...)` with the original key and exact `CopyOutPlanId`. A publication acknowledgment is required; Materialized cannot implicitly authorize, publish or rebuild an output. An earlier publication pause refuses.
2. Check current recorded attachment exclusions and the pinned target closure. The installed-only native verifier requires the original private staging-parent identities, an absent original stage slot, the Plan's exact destination-parent chain, the original installed root and locator native identities, exact locator bytes and the complete target State. It uses the existing restricted ownership, mode, mount and no-follow profile.
3. Sync the bound staging parent, destination parent, installed tree and locator. Reobserve the complete State and rewalk the bound parent and owned root after sync. A benign mtime change can still verify as the exact State; the fresh inventory digest need not match the historical publication digest.
4. One short SQLite transaction rechecks the exact Plan, Applying authority, publication receipt, absence of a competing materialization outcome and current attachment exclusions. It inserts `copy_out_materialized` with the Plan, exact publication digest, target State and fresh native inventory digest. Native scans, object reads and syncs occur outside this transaction.

The new immutable table references the acknowledged publication; its scope trigger binds the exact publication digest and Plan target State. `copy_out_materialized_pin` exposes the original operation, Plan, Space, key and protected root. Existing Plan, Prepared and Applying pins remain retained. This transition does not change source files, cursor, Save allocator or history, select a different Save, remove the locator or release any retained input.

`CopyOutMaterializedReader.inspect_copy_out_materialized(space, key)` returns the historical `MaterializedCopyOut`, a `PausedCopyOutMaterialization`, or no result. `verify_copy_out_materialized` additionally checks the current placement, locator, target closure and whole installed State for a recorded positive result. It writes no phase and does not replace the historical proof. Inspection and original-key writer replay remain historical after later source Saves, output edits or relocation; explicit verification reports current drift. Wrong-key and changed-Plan requests refuse.

[Materialized API](../../../python/src/yeokcham/copy_out_materialized_store.py) · [Schema](../../../python/src/yeokcham/copy_out_materialized_schema.py) · [Installed-only verifier](../../../python/src/yeokcham/copy_out_publish_native.py) · [Publication baseline](M2_3B30_COPY_OUT_APPLYING_REPORT.md) · [D4 native order](../D4_BLOCKER_RESOLUTION.md#82-exact-durable-facts-and-native-order)

## Refusal, uncertainty and replay

A failed installed-State, locator, placement, retained-input or native-sync check records an immutable materialization pause linked to the exact publication. The pause and Materialized proof cannot coexist. A durable pause requires future explicit Recovery; restoring matching bytes or missing content does not clear it. The acknowledged publication remains historical and all encountered files and protected roots remain available. Missing or substituted output never triggers installation, reconstruction, marker adoption or a relocation search.

SQLite commit I/O/capacity failures report UncertainCommit with the original cause. If recording a pause fails, the metadata error also retains the original materialization refusal as a note. Reopen and inspect the original key. A retry after an uncommitted proof must freshly verify the installed result; a committed proof replays without touching today's output. Strict readers refuse a hot journal; only the admitted writer performs SQLite recovery. Later work is preserved in either case.

The proof records a verified boundary. It does not exclude arbitrary external writes after verification, make the filesystem observation a global transaction, or establish today's placement through historical replay. Final result, retention transfer and cleanup remain separate transitions.

## Qualification

All 48 new cases passed: 46 cases in the main qualification run and two independent attachment-scope cases. The latter admit another Space's attachment using the destination parent as staging, both before native verification and just after it. The final SQL exclusion check refuses Materialized even when the installed State and parent identities remain exact. The independent Space completes its attachment while the copy-out keeps its own source cursor and roots.

The real writer and separate reader are exercised with disposable fixtures. Oracles compare raw bytes/names, symlink targets, executable modes, directory membership, device/inode evidence, native identities from the independent C probe, locator bytes, direct SQL rows and retained content. Rich and empty States pass. Tests forbid publication, rebuilding and `renameat2` throughout Materialized and its crash retries.

| Boundary or change | Observed result |
| --- | --- |
| Death after either parent sync, tree/locator sync, final verification, before proof COMMIT, during journal sync or immediately after COMMIT | Independent SQL distinguishes the acknowledged publication from committed Materialized. Concurrent original-key retries converge on one proof; native identities and bytes remain unchanged. |
| IOERR at journal sync or FULL at database write for proof or pause COMMIT | The preceding SQL authority survives recovery. Installed files and publication receipt remain. The original key resolves uncertainty without installation or rebuilding. |
| Death before/during/after pause COMMIT | Later output bytes survive. Reopen distinguishes an unrecorded refusal from the durable pause, and retry never repairs or overwrites those bytes. |
| EIO/ENOSPC at staging-parent, destination-parent, locator or installed-file fsync | No Materialized proof is recorded. The phase pause retains the installed tree and target pins. |
| Bytes changed with preserved mtime, executable-mode drift, link/type substitution, extra files or locator children, copied marker/root, rebound or symlinked parent, missing output or reappeared stage slot | The publication receipt is insufficient. Fresh verification refuses and retains all encountered data and the original publication association. |
| Bytes, locator identity, parent binding or unexpected root `.git` change after sync | The final survey/binding checks refuse before proof COMMIT and preserve both relocated originals and replacements. |
| Missing pinned State object | Materialized pauses despite intact installed bytes. Returning the object does not implicitly resume the paused operation. |
| Later source continuation/relocation and later output edits/replacement after Materialized | Historical writer replay and inspection return the exact receipt. Explicit reader verification detects current drift and changes no SQL result. |
| SQL association, immutability and exclusivity negatives | Wrong publication or State, mutation, deletion, pause after Materialized and Materialized after pause all refuse. |

All 1,138 predecessor cases and 12 installed-wheel cases passed. Together with the 48 new cases, the completed runs have zero failures, errors or skips. The union of completed testcase identities exactly matches both the predecessor and new-case collection manifests, with no duplicates or omissions. The sdist and wheel built successfully; all 94 Python source files matched both the sdist and installed package. All 28 predecessor schema hashes matched the starting checkout. Ruff lint/format, strict mypy, frozen operation vectors, the ownership control probe, documentation links and whitespace checks passed.

## Environment and reproduction

Runtime admission passed for CPython 3.14.8 and the qualified SQLite 3.54.0 binary/source/options on Linux x86-64 `7.2.15-1-omarchy`, glibc 2.44 and local noatime Btrfs `/home`. Fixtures, logs, native probes, collection manifests, XML receipts, package copies and preservation evidence are retained outside the checkout under `/home/gongahkia/ycm31`. The 47 predecessor receipts are in `regression/`; new cases use `new.xml` and `scope.xml`, wheel cases use `wheel.xml`, and `qualification-summary.json` records the completed totals.

The initial unchanged publication run failed with six failures and 58 fixture errors, and the first new fixture failed during C compilation, because `/tmp` returned EDQUOT. The tmpfs had free filesystem capacity but enforced a user quota. The existing 127 MB Yeokcham test environment was copied to `test-env/` on Btrfs; 4,481 entries were checked for bytes, modes and symlink targets before reclaiming the tmpfs copy. `/tmp/yeokcham-m1a1-env` remains a symlink to that verified environment, preserving the launcher path. `test-env-relocation.json` retains the manifest. Runtime admission and a 1 MiB tmpfs write passed afterward; the unchanged publication retry passed all 64 cases. Compiler/build temporary files use the external Btrfs `tmp/` directory; the observer's admitted `/tmp` spool was not changed.

Strict mypy also caught a draft helper name colliding with inherited restore readers. The copy-out helper was renamed before qualification; the inherited restore reader interfaces remain intact. Draft lint findings were corrected. An intentional chat interruption stopped the first predecessor runners; their completed receipts were retained, and only unfinished files were restarted with separate logs and fixture roots.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export TMPDIR="$SCRATCH/tmp" HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
mkdir -p "$TMPDIR"
"$TEST_PYTHON" -m pytest -q -p no:cacheprovider \
  python/tests/test_copy_out_materialized_store.py \
  --basetemp="$BTRFS_FIXTURES/new" --junitxml="$SCRATCH/new.xml"
suite_index=0
for suite_file in python/tests/test_*.py; do
  test "$suite_file" = python/tests/test_copy_out_materialized_store.py && continue
  suite_index=$((suite_index + 1))
  "$TEST_PYTHON" -m pytest -q -p no:cacheprovider "$suite_file" \
    --basetemp="$BTRFS_FIXTURES/p$suite_index" \
    --junitxml="$SCRATCH/p$suite_index.xml" || exit
done
ruff check --no-cache python/src python/tests
ruff format --check --no-cache python/src python/tests
mypy --strict --cache-dir="$SCRATCH/mypy" python/src
make docs-check
git diff --check
```

Next is the durable copy-out result, retention transfer and verified cleanup of only the owned locator. Explicit Recovery from durable publication/materialization pauses and exact relocation readmission remain gated. Keep the original Plan, operation, token, receipt history, source cursor/history and retained roots. Complete the remaining copy-out N01–N15 and fidelity qualification, including historical symlink/history fixtures, before executor promotion.

The profile is fresh-only; no implicit old-store upgrade is provided. Not run here: real-data application, migration, external data publication, final-result/retention/cleanup transitions, explicit Recovery, new platform/case-alias/mount qualification, OCaml builds/full CI or hardware power-loss/reboot/remount qualification. The historical OCaml defect remains open.
