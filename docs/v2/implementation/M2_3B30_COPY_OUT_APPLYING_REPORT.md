# M2.3B.30 Authorize Applying and exclusively publish copy-out

Fresh `attached-copy-out-applying-v1` stores durably authorize and acknowledge one whole-directory copy-out publication. The starting checkout was clean on `main` at `266073d32db15e31d56053c3330ac1c48aa7a950`. Commit `3a8fe29` shares exact native image verification between placements; `b36e101` adds Applying, exclusive publication, historical receipts and retained pauses. This tranche stops before Materialized and the final result/retention/cleanup transitions.

## API and durable authority

1. Obtain the existing exact Plan, sealed stage and Prepared receipt on `CopyOutApplyingStore`. Call `begin_copy_out(space, key=..., plan=...)` with the original key and exact `CopyOutPlanId`. It rechecks the pinned target closure, sealed inventory, native bindings, locator and absent destination under the Plan's bound parent. One short SQLite transaction records the exact Prepared Plan, operation, sealed attempt token and evidence in `copy_out_applying`. No file moves during authorization.
2. Call `publish_copy_out` with that same key and Plan. It requires the durable Applying row. The writer rechecks recorded attachment exclusions and retained content before entering the native publisher. SQLite remains the sole phase authority; the locator supplies no independent authorization.
3. With an exact private stage and absent destination, reverify and sync the full staged State and locator. Reopen the bound staging and destination parents without following symlinks, recheck the exact stage root/locator, and invoke directory-relative Linux `renameat2` with **RENAME_NOREPLACE only**. Existing empty directories, files and links are never exchanged or replaced. There is no replacing or recursive-population fallback.
4. Sync the original staging-parent and destination-parent handles. Reopen and verify the installed root's native identity, exact owned locator and whole target State; sync the tree and locator and rewalk the requested parent binding. Only then does a short transaction record `copy_out_published` with the fresh inventory digest. The returned `PublishedCopyOut` is a physical publication acknowledgment under Applying, not Materialized, Done or the final export result.

`CopyOutApplyingReader.inspect_copy_out_applying(space, key)` reads the historical `ApplyingCopyOut` authorization. `inspect_copy_out_publication` returns a historical `PublishedCopyOut`, a `PausedCopyOut`, or no outcome yet. Same-key authorization and acknowledged-publication retries replay their recorded receipts without resampling or rewriting today's source or output. A different Plan under the key refuses. New publication work always checks the current physical pair.

The schema requires Applying to match the immutable Prepared association. Publication and pause rows reference that authority, are immutable and retained, and cannot coexist for a Plan. `copy_out_applying_pin` exposes the same operation, Plan, Space, original key and target root as the retained Prepared pin. No pins, source cursor, Save counter or history are released or changed by this tranche. Ordinary source continuation and physical source relocation do not change which exact Save is exported.

[Applying API](../../../python/src/yeokcham/copy_out_applying_store.py) · [Schema](../../../python/src/yeokcham/copy_out_applying_schema.py) · [Native publisher](../../../python/src/yeokcham/copy_out_publish_native.py) · [Prepared baseline](M2_3B29_COPY_OUT_PREPARED_REPORT.md) · [D4 native order](../D4_BLOCKER_RESOLUTION.md#82-exact-durable-facts-and-native-order)

## Interrupted publication and refusal

An Applying retry classifies the original stage slot and destination. A still-staged exact tree with an absent destination may perform its authorized rename. An absent stage and the exact installed root, own locator and complete target permit verification and sync only; that retry does not rename, rebuild, allocate another token or fill the destination. Benign installed-file mtime changes with exact bytes can pass this post-pair check; the fresh digest need not equal the private seal's metadata digest.

An occupied destination while the stage survives returns DestinationExists. Missing or substituted parents, an unknown placement, copied markers, changed bytes, a replaced native root or locator, or failed native sync return RecoveryRequired. A separate short transaction records a pause under the original Applying authority. A durable pause blocks subsequent publication under that key pending explicit Recovery. The phase and all inputs remain retained; there is no deletion or automatic relocation search. The explicit Recovery transition itself remains unimplemented.

If recording a publication acknowledgment or pause suffers a SQLite commit error, the writer reports UncertainCommit with the original SQLite cause. A pause-write error also retains the preceding publication refusal as an exception note. Reopen and inspect the original key; do not infer the phase from the filesystem alone. Strict independent readers refuse a hot journal; the admitted writer performs SQLite recovery without deleting journal files.

The native profile retains the existing Linux/Btrfs ownership, mode, no-follow, mount and namespace restrictions. Parent handles can outlive relocation by an external writer; sync through those handles does not establish success at the requested spelling. Fresh binding and whole-tree checks precede acknowledgment. These observations do not promise exclusion against arbitrary same-user writes after a check. Later Materialized verification must independently establish its own boundary.

## Qualification

All **64 new cases**, **1,074 predecessor regressions** and **17 installed-wheel cases** passed, with zero failures, errors or skips in the completed runs. The 64 new cases were checked in a 62-case run plus the two pause-write fault cases. Testcase identities from the completed XML receipts exactly cover both collections, with no duplicate or omitted cases. All four predecessor runners completed normally; each test file retained its own receipt. Initial draft lint findings were corrected before final verification.

The fixtures drive the real writer and separate reader. Independent checks use raw bytes/names, symlink targets, executable modes, directory membership, device/inode pairs, the C native-handle probe, direct SQLite reads and retained-content verification. The rich and empty trees publish at their original staged identities. Source history/counter and stage-attempt rows are checked independently across moves and retries.

| Boundary or interference | Observed result |
| --- | --- |
| Death during authorization sync, before COMMIT, during journal sync, or immediately after COMMIT | No native publication; Prepared remains protected. SQL distinguishes absent versus committed Applying. Original-key retries authorize once and publish once. |
| Death before rename, just after rename, after either parent sync, after verification, before acknowledgment COMMIT, during journal sync, or after acknowledgment COMMIT | Reopen distinguishes the exact pre/post pair. Concurrent same-key retries converge on one acknowledgment. An external rename log and native identities record one rename across the interrupted attempt and retries. |
| IOERR at SQLite journal sync or FULL at database write for authorization, acknowledgment or pause | The preceding SQL authority survives recovery. An already-installed tree stays installed; an uninstalled stage stays private. The original key resolves uncertainty without another installation. |
| Death before/during/after pause COMMIT | The occupied foreign output and private stage survive. SQL distinguishes an unrecorded refusal from the retained pause. Retry does not replace the occupant. |
| EIO/ENOSPC at staging-parent, destination-parent or installed-locator fsync after rename | The whole installed tree and all pins remain; Applying records a pause and no publication acknowledgment. |
| Destination/parent/locator/stage drift, byte changes with preserved mtime, copied marker/root, both names present, or both names absent | Refusal/pause preserves all encountered trees and retained inputs. No adoption, rebuilding, cleanup or extra rename occurs. |
| Parent or private slot substituted at the final pre-rename boundary; destination parent relocated and replaced just after rename | Native checks refuse the substituted placement. The installed tree in the relocated parent and the foreign replacement remain available. |
| Unsupported no-replace flags/system call, EXDEV, permission or I/O/capacity errors | The call uses flag 1 once, refuses, and retains the private tree. Tests forbid replacing rename/replace fallbacks. |
| Two distinct repositories race for one absent leaf | Both controlled winner orders and a simultaneous release pass. Exactly one native publication wins; the loser retains its stage and pins with DestinationExists. Equal target bytes do not admit the other claim. The pending locator blocks nested cooperative planning. |

The sdist and wheel built successfully. All 92 Python source files matched both the sdist and installed wheel. All 27 predecessor schema hashes matched the starting checkout. Ruff lint and formatting, strict mypy, frozen operation vectors, the ownership control probe, documentation links and whitespace checks passed.

## Reproduce and continue

The admitted host is Linux x86-64 `7.2.15-1-omarchy`, glibc 2.44, local noatime Btrfs `/home`, CPython 3.14.8 and the exact SQLite 3.54.0 binary/source/options. Runtime admission passed. This run used `/tmp/yeokcham-m1a1-env/bin/python`. Disposable fixtures, package copies, native probes, logs, collection manifests, XML receipts and `qualification-summary.json` are retained outside the checkout under `/home/gongahkia/yca30`. The 46 predecessor receipts are in its `regression/` directory; the new cases use `new.xml` and `pause.xml`, and wheel cases use `wheel.xml`.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
"$TEST_PYTHON" -m pytest -q -p no:cacheprovider \
  python/tests/test_copy_out_applying_store.py \
  --basetemp="$BTRFS_FIXTURES/new" --junitxml="$SCRATCH/new.xml"
suite_index=0
for suite_file in python/tests/test_*.py; do
  test "$suite_file" = python/tests/test_copy_out_applying_store.py && continue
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

Next is Materialized with a fresh installed-tree/locator/parent proof, then the durable copy-out result, retention and verified cleanup of only the owned locator. Durable Paused operations need an explicit exact Recovery intent before resumption or relocation readmission. Keep the original Plan, operation, token, source history and protected roots. An acknowledged publication retry is historical and does not establish today's placement. Complete the remaining copy-out N01–N15 and fidelity qualification, including its historical symlink/history fixtures, before executor promotion; the earlier private-restore qualification does not close those copy-out gates.

The profile is fresh-only; no old store is upgraded implicitly. Copy-out is not promoted to a complete executor. Not run here: real-data application, migration, external data publication, OCaml builds/full CI, new platform/case-alias/mount qualification, physical power-loss/reboot/remount tests, Materialized/final-result transitions or locator cleanup. The historical OCaml defect remains open.
