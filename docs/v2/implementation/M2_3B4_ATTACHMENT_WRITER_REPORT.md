# M2.3B.4 writable Space attachment and original-token retry

**Writable admission, absent-only publication and original-token retry: PASS for the restricted fresh profile.** The holder of the original key and token can complete a sealed attachment after interruption. An activation row alone supplies historical evidence. A writer returns the claim and seal identifiers only after checking the installed image, syncing it and both parents, and confirming the exact SQLite activation. The read-only reader continues to expose placement and recorded phase separately.

## Writable path

- `AttachmentWriter.initialize` creates an absent fresh `attached-reference-v1` store using the existing exact schema and FORMAT. The writer uses the existing Space and publication locks and the exclusive metadata lease. The original private v1 and detached-pending-v1 schemas and FORMAT bytes retain their existing adapters.
- Before an on-disk writable SQLite open, the writer checks FORMAT and the pinned main image's binding, header, exact schema and repository. It refuses WAL, SHM and unqualified rollback journals. A private same-device mode-0600 regular single-link rollback journal can be recovered by SQLite while the exclusive metadata lease is held. The writer rechecks the recovered profile and uses DELETE journaling, synchronous EXTRA, foreign keys and recursive triggers. It caps SQLite page growth at the reader's 64 MiB image limit. The descriptor preflight and lease assume cooperative clients and stable owner-controlled store paths.
- The caller registers the Space and supplies the original request key and a fresh random 16-byte `AttachmentToken`. Retain both before requesting attachment. The destination and staging parents must already exist, be private and disjoint, and resolve inside the qualified noatime Btrfs scope. The destination is one absent child. `attach` durably claims the empty State, constructs and syncs its private stage, commits the exact seal, and installs using descriptor-relative `RENAME_NOREPLACE`. A competing store can retain its own sealed stage and claim even after losing the native destination slot.
- `resume` checks the original key and token and verifies the retained empty-State closure. It can resume an absent stage after claim COMMIT, publish a sealed private stage, or confirm an installed image. An unsealed occupied stage, replaced marker, occupied destination, unexpected ordinary child, or changed native binding requires recovery and preserves existing bytes.
- Even if activation already exists, replay verifies the sealed empty image and both original parent bindings, syncs marker, metadata, root, staging parent and destination parent, and then confirms the exact activation and database durability. Another fresh native check precedes the receipt. If a recorded attachment has acquired ordinary files, this conservative replay refuses. The historical row cannot by itself prove a prior trusted activation. The read-only reader can still report its placement, Saves and drafts.

[Writer API](../../../python/src/yeokcham/attachment_writer.py) · [Attachment reader](../../../python/src/yeokcham/attachment_reader.py) · [Attachment contract](M2_3B2_ATTACHMENT_CONTRACT.md) · [Prior reader qualification](M2_3B3_ATTACHMENT_READER_REPORT.md)

## Verification

The retained counterexample again admitted a raw activation row as active after interruption before either parent synced. The initial writer RED failed because the writer API was absent. Before provisioning was added, the fresh-store and durable-claim-only tests failed while the unsealed-stage refusal passed. The scoped writer cases now exercise the real adapter against independent SQL and native fixtures.

The tests kill separate writer processes during activation's journal and database sync, and during the destination parent sync after fresh native publication. Reopen and original-token retry recover one matching activation. Parent EIO injection keeps activation pending, and both competing original-token callers return the same previously committed claim and seal. A forced late destination arrival hits native no-replace while preserving both the foreign file and the sealed stage. The independent reader refuses a surviving rollback journal and preserves its bytes.

All 24 focused writer cases passed. The full regression passed 648 tests with zero failures, errors or skips and 553 passing Hypothesis examples across 17 properties. All 30 retained native cases, all 15 recovery reference groups and both M2.3B.2 attachment probes passed. Ruff lint and formatting, strict mypy, documentation links and tracked and untracked whitespace checks passed.

Run with the admitted CPython 3.14.8 and SQLite 3.54.0 build on Linux x86-64, with `SCRATCH` on a disposable external noatime Btrfs `/home` path. The retained native fixture suites also need a disposable tmpfs path for their second device.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
"$TEST_PYTHON" -m pytest -p no:cacheprovider python/tests/test_attachment_writer.py --basetemp="$SCRATCH/writer"
"$TEST_PYTHON" -m pytest -p no:cacheprovider python/tests --basetemp="$SCRATCH/full" --hypothesis-show-statistics --junitxml="$SCRATCH/full.xml"
ruff check --no-cache python/src python/tests
ruff format --check --no-cache python/src python/tests
mypy --strict --cache-dir "$SCRATCH/mypy" python/src
make docs-check
git diff --check
git diff --cached --check
```

The installed wheel smoke test initialized a new store, published a root, replayed it after reopen, and inspected it through the independent reader. Two independent installed-wheel processes also published distinct native roots for two Spaces in one fresh store. All filesystem mutation and fault injection during verification used disposable trees. Physical power loss, reboot, remount and concurrent interference by an uncooperative owner remain outside this qualification. [Writer tests](../../../python/tests/test_attachment_writer.py) · [Retained native and fault reproduction](M2_3B2_QUALIFICATION.md#reproduction-and-regression)

Starting and final HEAD were `86bfa4ad1ae8e22d29105c94cc178d8dfd945a1d`. The index and all 638 pre-existing file modes matched. Of those files, 631 retained the same hash. The seven scoped changes are the handoff and the existing native, canonical control, reader, schema and detached-adapter integration files. The prior reports, probes and tests retained their original bytes. The detached and attached DDL SHA-256 values remained `a34b4e2d75d646f5a2ec7baaf1f52cff6ae872847438cdbbed3a22408e22693b` and `5a79fa2c9ffc57bdaebcbd4873130688b9f64eddb9834cbf43b192df7a63e2b4`, respectively.

## Continuation

The next gate is persistent executable-operation ownership over an independently admitted attachment. Keep the exact `attached-reference-v1` schema intact as operation metadata evolves. Establish original-key SQL identity, phase transitions and retention pins before attempting restore publication. Qualify readmission of ordinary working contents and attached observation before an operation can rely on a live working-tree proof. The writer's empty-image retry rule and the reader's placement result supply no such proof. Historical OCaml copy-out, Python executor isolation, destructive restoration and migration remain gated. [Operation contract](M2_3A_OPERATION_CONTRACT.md) · [Historical copy-out diagnosis](M2_0_COPYOUT_DIAGNOSIS.md)
