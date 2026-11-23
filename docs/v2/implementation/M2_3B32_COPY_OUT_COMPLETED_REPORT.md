# M2.3B.32 Durable copy-out result and completed retention

Fresh `attached-copy-out-completed-v1` stores can commit the exact **copy-out result**, then transfer retained inputs to **Done** (`Completed`). The starting checkout was clean on `main` at `2d7b1a18766f6b845daaae4399ac98d52fb70dfd`. Commit `72a92ea` adds control-only placement verification; `01f73d0` adds the result, retention owner, reader/writer and qualification cases. This tranche implements D4 §8.2 step 7 through root transfer; owned-locator cleanup remains separate.

## Result, retention and replay

`CopyOutCompletedStore` retains the existing Plan, staged attempt, Prepared, Applying, publication and Materialized interfaces. `commit_copy_out(space, key=..., plan=...)` requires the original key, exact `CopyOutPlanId` and a positive Materialized proof. It verifies the complete retained target closure, current recorded attachment exclusions, original staging parents, absent sealed-stage slot, bound destination-parent chain, installed root and exact owned locator. The placement check opens only control handles; it does not scan or rewrite later user contents. A short SQLite transaction rechecks the exact Plan/proof, pending root owner and attachment exclusions, then records the Materialized association in `copy_out_result`.

The result exposes the exact Save occurrence and original raw destination spelling through the immutable Plan. The spelling describes the recorded request, not a promise about today's location. The result allocates no Save, changes no source cursor, counter, accepted basis or history, and performs no publication, reconstruction or locator cleanup. A missing or substituted root/locator/parent before the first result records a result pause. Later ordinary file edits, extra user files, root `.git` data and unexpected locator-directory children remain intact. The check records a verified boundary; it does not freeze arbitrary external writers through SQL commit. This distinction follows D4 §8.3's pending-location rule and §12's requirement to preserve edits after Materialized while revalidating actual commit dependencies.

`complete_copy_out(space, key=..., plan=...)` requires the durable result and verifies its complete retained target closure. One short transaction rechecks the original associations and pending root owner, inserts the exact operation/sealed-token/State association in `copy_out_completed`, and validates the completed root owner. The returned `CompletedCopyOut.label` is **Done**. First completion and result/completion replay do not inspect today's output placement or contents: after result commit, external relocation, substitution, marker changes or later file edits cannot turn a historical result into another filesystem operation.

`CopyOutCompletedReader.inspect_copy_out_result(space, key)` and `inspect_copy_out_completed(space, key)` expose historical receipts or phase-specific pauses. Original-key writer replay returns the same receipts even after later source Saves, output changes or unavailable CAS content. Explicit inherited `verify_copy_out_materialized` remains the separate current-State/placement check. Completion does not claim the output still matches its Save today.

[Result and completion API](../../../python/src/yeokcham/copy_out_completed_store.py) · [Schema](../../../python/src/yeokcham/copy_out_completed_schema.py) · [Placement verifier](../../../python/src/yeokcham/copy_out_publish_native.py) · [Materialized baseline](M2_3B31_COPY_OUT_MATERIALIZED_REPORT.md) · [D4 native order](../D4_BLOCKER_RESOLUTION.md#82-exact-durable-facts-and-native-order) · [D4 later work](../D4_BLOCKER_RESOLUTION.md#12-recovery-and-baseline-copyout-disposition)

## Atomic ownership and retained uncertainty

`copy_out_root_pin` exposes one authoritative retention owner per Plan. Before Completed it selects `copy_out_pending_pin`, including Plans without a stage request; afterward it selects `copy_out_completed_pin`, owned by the original operation. The single Completed insert changes both views atomically. In this fresh profile only, the earlier Plan/Prepared/Applying/Materialized pin views expose pending ownership and stop selecting the completed Plan. Historical receipt tables remain immutable and available. No old profile or frozen schema changes.

`copy_out_completed_attempt` retains the original operation's association with every recorded private attempt, including interrupted unsealed attempts. Its `sealed` column identifies the exact installed attempt. It does not verify a private slot's current native ownership, establish CAS coverage of unexpected data, or authorize deletion. All physical attempts, unexpected data and locator children are preserved. There is no GC, physical reclamation or cleanup transition in this tranche.

Missing or corrupt retained inputs pause result/completion without releasing pending roots. A namespace/control refusal before the first result also pauses under the exact Materialized proof. Pauses are immutable, mutually exclusive with their corresponding positive outcomes and require future explicit Recovery; restoring an object or pathname does not clear them. SQL scope triggers reject mismatched proofs, operations, tokens and States. Independent SQL readers observe pending ownership before Completed commit and completed ownership afterward.

SQLite commit I/O/capacity failures report UncertainCommit with the original cause. Failure to record a pause retains the original refusal as an error note. Reopen under the admitted writer to recover SQLite, then inspect/retry the original key. Strict readers refuse a hot journal. An uncommitted result must recheck its inputs and placement; a committed result replays historically. An uncommitted completion must recheck retained inputs, while committed completion replays without live output or CAS checks.

## Qualification

All 56 new cases and all 1,186 predecessor cases passed, with zero failures, errors or skips in the completed primary receipts. Their testcase identities exactly cover the 1,242-case collection once, without duplicates or omissions. Supplemental runs passed all 18 metadata-preservation cases and 14 installed-wheel cases. `qualification-summary.json` records the primary and supplemental receipts.

The sdist and wheel built successfully, and all 96 packaged Python source files matched both the sdist and installed package. All 29 predecessor schema source hashes matched the starting checkout; their DDL digests are retained in `schema-runtime.json`. Ruff lint/format, strict mypy, frozen operation vectors, the ownership control probe, documentation links and whitespace checks passed. The 48 predecessor receipts are in `regression/`; `final-new.xml`, `controls.xml` and `wheel.xml` retain the new and supplemental results.

The fixtures use the real writer and separate reader, direct SQLite queries, byte/name/mode/symlink inventories, device/inode evidence, the independent C native-identity probe and retained object reads. They cover rich and empty States, distinct Save occurrences with the same State, later source continuation/relocation, multiple independent copy-out Plans, and preservation of interrupted unsealed attempts.

| Boundary or change | Observed result |
| --- | --- |
| Death after placement/input verification, before result or Completed COMMIT, during journal sync, or immediately after COMMIT | SQL distinguishes each committed boundary. Exactly one pending/completed root owner survives. Concurrent retries converge on the same original-key result; bytes and native identities remain intact. |
| IOERR at journal sync or FULL at database write for either positive or pause COMMIT | Writer recovery retains the preceding metadata authority and pins. The original key resolves uncertainty without publication or rebuilding. |
| Death before/during/after result-pause or completion-pause COMMIT | Original proof and pending roots stay retained. Retry distinguishes an unrecorded refusal from a durable pause. |
| Later output bytes, extra locator children or root `.git` after Materialized | First result preserves later work without another whole-tree scan. Completion transfers only retained metadata ownership. |
| Missing/replaced output, rebound parent, edited/replaced locator or reappeared stage slot before first result | Result pauses and preserves originals and replacements. The same changes after a durable result do not invalidate completion or historical replay. |
| Another Space records the destination parent as attachment staging before or just after placement verification | First result refuses, including through its final SQL exclusion check. The independent attachment remains valid and the copy-out keeps its own source cursor and pending pins. |
| Missing/corrupt retained State at first result or first completion | Phase pause retains the exact Materialized association and pending owner. Returning the object does not implicitly resume it. |
| Later source Save, same-State distinct target Save or another copy-out Plan | Exact occurrence, original key and result remain distinct. Old replay leaves the new cursor/Plan untouched. |
| Interrupted unsealed private attempt with later unexpected work | Completed retains all recorded attempt associations and the original bytes/native identities; no cleanup occurs. |
| SQL scope/immutability/exclusivity negatives and independent reader at COMMIT | Invalid associations and mutation/deletion refuse. The visible root owner changes atomically with Completed. |

## Environment and reproduction

Runtime admission passed for CPython 3.14.8 and the exact SQLite 3.54.0 binary/source/options on Linux x86-64 `7.2.15-1-omarchy`, glibc 2.44 and local noatime Btrfs `/home`. Disposable fixtures, logs, probes, manifests, XML receipts and package copies are retained outside the checkout under `/home/gongahkia/ycr32`. Use its external Btrfs `tmp/` for compiler/build scratch; the admitted observation spool remains unchanged.

An early focused launch ended without a completed receipt; its retry exited 127 because `/tmp/yeokcham-m1a1-env` was absent. The preserved Btrfs environment at `/home/gongahkia/ycm31/test-env` remained available. Restoring its original launcher symlink, rerunning admission and a 1 MiB tmpfs write allowed the qualified runs to continue. No admitted observation-spool or runtime-profile change was made.

One regression launcher reported exit 143 when its tool session was reaped, although all ten child commands in that group had already logged exit 0 and produced passing receipts. A receipt-checked resume skipped those completed files and exited 0; the final coverage audit includes every predecessor case. The original launcher log and resume log are preserved.

The first package build used `--no-isolation` and refused because setuptools was not installed in that preserved test environment. The normal isolated build installed its declared build dependency in a temporary environment and successfully produced both artifacts. Draft import-order findings were corrected; final Ruff lint/format and strict mypy passed. The main new-case receipt contains 56 cases; `controls.xml` repeats 18 of them after adding explicit byte inventories of the locator directory, and `wheel.xml` repeats 14 against the installed package. Supplemental runs are counted separately from distinct-case coverage. Earlier focused receipts and logs are preserved rather than included in final coverage.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export TMPDIR="$SCRATCH/tmp" HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
mkdir -p "$TMPDIR"
"$TEST_PYTHON" -m pytest -q -p no:cacheprovider \
  python/tests/test_copy_out_completed_store.py \
  --basetemp="$BTRFS_FIXTURES/new" --junitxml="$SCRATCH/new.xml"
suite_index=0
for suite_file in python/tests/test_*.py; do
  test "$suite_file" = python/tests/test_copy_out_completed_store.py && continue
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

Next is verified cleanup of only the owned locator after durable completion. Revalidate native ownership through bound handles, retain unexpected metadata children and report deferred cleanup. Explicit Recovery from durable publication/materialization/result/completion pauses and exact relocation readmission remain gated. Preserve the original Plan, operation, token, historical receipts, source cursor/history, completed root and every attempt association. Complete the remaining copy-out N01–N15 and fidelity qualification, including historical symlink/history fixtures, before executor promotion.

The profile is fresh-only; no implicit old-store upgrade is provided. Not run here: real-data application, migration, external data publication, owned-locator cleanup, explicit Recovery, new platform/case-alias/mount qualification, OCaml builds/full CI or hardware power-loss/reboot/remount qualification. The historical OCaml defect remains open.
