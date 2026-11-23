# M2.3B.29 Record Prepared for private copy-out

Fresh `attached-copy-out-prepared-v1` stores can record **Prepared** for the exact sealed private stage. This tranche ends before Applying or destination publication. The starting checkout was clean on `main` at `112365b4f1687e8c3fcbb34d733eb1e3f0e3d729`; implementation and tests are committed as `2ab4f14230b0267a6023fd18ab93367e7ba549ac`.

## Transition and receipt

1. Use the existing Plan and staging methods on `CopyOutPreparedStore`. Call `prepare_copy_out(space, key=..., plan=...)` with the original key and exact `CopyOutPlanId`. A Plan without a sealed stage refuses; preparation neither builds another attempt nor allocates another operation or token.
2. Recheck the Plan's bound destination parent, still-absent leaf and private store. Verify the complete pinned target closure, then reverify and sync the staged State, separate DestinationClaim-v1 locator and all five recorded native bindings. The resulting inventory digest must equal the original seal. Recheck the bound destination and its absence after verification.
3. Under the existing source-Space writer lock and shared publication gate, one short SQLite transaction rechecks the immutable Plan and seal, excludes recorded attachment roots, and inserts `copy_out_prepared`. Full native scans, object reads and syncs occur before this transaction.
4. Return `PreparedCopyOut(staged=...)`. `CopyOutPreparedReader.inspect_copy_out_prepared(space, key)` inspects that historical receipt. Repeating `prepare_copy_out` under the original key and exact Plan returns the recorded receipt and seals the metadata database without resampling today's stage, output or source tree. A different Plan under that key refuses.

The new table binds the Plan, unique operation, sealed attempt token and inventory digest. Foreign keys and an insert trigger require the exact sealed association; update/delete triggers retain it. Its immutable Plan already binds the original key, exact Save occurrence and State, raw destination, parent/store identities and source attachment. Its immutable stage already binds the locator bytes and native placement. `copy_out_prepared_pin` exposes the operation, Plan, Space, original key and protected target root together. The earlier Plan pin remains retained; there is no root-release interval or fresh safety State for this absent-destination operation.

Prepared owns the recorded private stage and retained inputs. It acquires no destination entry and takes no persistent restore owner over the source Space. Ordinary source Saves can continue; preparation also works after source relocation without observing its current files. Native or content refusal preserves the seal, attempts, locator and stage, including unexpected entries. There is no cleanup path in this tranche.

The fresh profile derives from B28 without changing its schema or admitting an implicit upgrade. Earlier stores keep their exact formats. Prepared is evidence of the checked boundary, not a reservation against an external writer arriving later. Applying must revalidate the placement and namespace before any eventual no-replace publication.

[Prepared API](../../../python/src/yeokcham/copy_out_prepared_store.py) · [Prepared schema](../../../python/src/yeokcham/copy_out_prepared_schema.py) · [B28 staging](M2_3B28_COPY_OUT_STAGE_REPORT.md) · [D4 native order](../D4_BLOCKER_RESOLUTION.md#82-exact-durable-facts-and-native-order)

## Qualification

The focused tests exercise the real writer and separate reader with disposable fixtures. Raw filesystem reads compare regular bytes, raw names, symlink targets, executable modes, directories and locator bytes. An independent C descriptor probe checks the recorded native mount/device/kind/handle values and cross-checks device/inode evidence. Separate SQLite connections inspect receipts, pins, attempts, source cursor/history and database integrity.

Cases cover complete and empty Saves; wrong key/Plan and missing seal; occupied empty/file/dangling-link destinations; replaced or symlinked parents; stage bytes changed with preserved mtime; replaced members, root, locator or staging parent; locator bytes/mode/extra-child drift; unexpected root `.git`; missing pinned content; drift after stage sync; and continuation/relocation of the source. SQL negatives include mixing two real operations and their sealed tokens, fabricated associations, mutation and deletion.

| Interruption or fault | Independent result and retry |
| --- | --- |
| SIGKILL after stage sync | Existing seal and native stage remain; no Prepared row. Original key prepares the same attempt. |
| SIGKILL after insertion, before COMMIT | SQLite rolls back Prepared; the sealed stage and Plan pins remain. Original key prepares the same attempt. |
| SIGKILL during rollback-journal sync | Strict reader refuses the hot journal. The admitted writer recovers it; independent SQL finds no Prepared row. Concurrent retries converge on one receipt. |
| SIGKILL immediately after COMMIT | Prepared survives the lost response. Concurrent retries return the original operation, token and evidence. |
| Locator or staged-file fsync EIO/ENOSPC | Native adapter returns RecoveryRequired with the underlying errno. Prepared remains absent; bytes, native identities and seal remain. Retry after the injected fault succeeds. |
| SQLite journal-sync IOERR or database-write FULL at COMMIT | UncertainCommit reports the original SQLite cause. Reopen and independent SQL dump match the preceding authority. Same-key retry records Prepared without another attempt. |

The historical receipt remains inspectable and replayable after a later Save, source relocation, private-stage relocation and arrival of a foreign output. Replay does not treat that later filesystem as a newly verified Prepared placement. A future Applying transition must perform its own checks.

All 34 focused cases, 1,040 predecessor regression cases and seven installed-wheel cases passed, with zero failures, errors or skips in those completed runs. The final sdist and wheel built successfully; all 89 Python source files matched both the sdist and installed package. All 26 predecessor schema hashes matched the starting checkout. Ruff lint/format, strict mypy, frozen operation vectors, the ownership control probe and documentation links passed.

The first broad regression process ended with exit 143 after reporting progress through 76%, without a final JUnit receipt or a reported test failure. Its termination cause is not verified. The first batch launcher then refused pytest-relative paths before running any tests; those paths were corrected to checkout-relative files. Three replacement batches also ended with exit 143 before a receipt; the fourth passed all 412 cases. Final qualification combines that completed batch with per-file receipts for the other 628 cases. The union of completed testcase identities exactly matches the 1,040-case predecessor collection, with no duplicates or omissions. Interrupted logs remain separate from the completed evidence. `qualification-summary.json`, `batch2-final.xml` and the 29 `file-results/*.xml` receipts are retained in the external qualification directory below.

## Reproduce and remaining gates

Qualification uses Linux x86-64 `7.2.15-1-omarchy`, glibc 2.44, local noatime Btrfs `/home`, CPython 3.14.8 and the admitted SQLite 3.54.0 binary/source/options. Runtime admission passed. The test interpreter is `/tmp/yeokcham-m1a1-env/bin/python`; fixtures, logs, JUnit receipts, package copies and build artifacts are outside the checkout under `/home/gongahkia/ycp29-work`.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
"$TEST_PYTHON" -m pytest -q -p no:cacheprovider \
  python/tests/test_copy_out_prepared_store.py \
  --basetemp="$BTRFS_FIXTURES/prepared"
suite_index=0
for suite_file in python/tests/test_*.py; do
  test "$suite_file" = python/tests/test_copy_out_prepared_store.py && continue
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

Next is durable Applying authorization and exclusive no-replace whole-directory publication, followed by interrupted-publication recovery, parent sync and whole-tree verification before Materialized, durable result/retention and verified cleanup of only the owned locator. Concurrent destination ownership and the remaining copy-out executor matrix must be qualified before promotion. Prepared replay does not authorize publication.

Not run here: copy-out publication/recovery/cleanup, real-data application, migration, shared acceptance, explicit relocation readmission, OCaml builds/full CI or hardware power-loss/reboot/remount qualification. The historical OCaml defect remains open. No source cursor, Save sequence or history is changed by Prepared.
