# M2.3B.3 read-only Space attachment admission

**Read-only attachment admission and placement diagnostics: PASS on the restricted profile. Durable attachment writer: PARTIAL.** The reader admits the exact M2.3B.2 reference profile, retains independently inspectable private history, and gives recorded activation and current native placement separate types. Provisioning, executable restoration and migration remain gated.

## What the reader establishes

- `AttachmentReader.open(path, repository)` accepts the exact `attached-reference-v1` FORMAT, header, repository, and 37 SQL schema definitions. Existing detached-pending-v1 and private v1 keep their matching adapters. The only edit to the detached adapter exposes its existing FORMAT prefix to the private read-only subclass.
- The Linux SQLite Unix VFS resolved both tested `/proc/self/fd` pathname variants back to the original pathname. The reader instead copies at most 64 MiB from the verified database descriptor under an exclusive cooperative metadata lease, checks file identity and mutation stamps, rechecks FORMAT and sidecars, then queries the image in memory. SQLite uses query-only mode, trusted schema off and memory temporary storage. The reader refuses rollback journals, WAL and SHM before copying and checks again afterward. It requires the `metadata-access` and `publication` locks to exist already. The reference fixture lacked the former and the tests add that same existing store lock before inspection.
- `inspect_claim(space)` returns a canonical, bounded claim/optional seal and a recorded phase. Recomputed digests and exact SQL projection checks bind the repository, Space, token, original key, native parent chain, slot, initial State and marker. A fabricated raw activation row is still reported as `ActivationRecorded`. It never produces current ownership or a flush receipt.
- `inspect_placement(space)` independently reopens the sealed native ancestry and matching staged or destination slot twice using no-follow, no-cross-mount descriptors. It compares the inode/device against statx, the unique mount, opaque Btrfs handles, and exact marker bytes, ownership and membership. Changed boot or mount reports `RecoveryRequired`. A byte-identical marker replacement and symlink report `ForeignOrSubstituted`. Placement evidence is bounded to its observation window and preserves the ordinary tree without evaluating it for activation or Save.
- The reader exposes the existing logical Space, history, verified State, request, root and draft reads without consulting working directories. The tests retain Save and draft reads across placement refusals and a malformed attachment projection. The 64 MiB metadata image cap and the exclusive cooperative lease apply to diagnostic reads in this profile. Large-store performance and behavior with noncooperating database writers remain outside this tranche.

[Attachment reader](../../../python/src/yeokcham/attachment_reader.py) · [Control projection](../../../python/src/yeokcham/attachment_control.py) · [Schema](../../../python/src/yeokcham/attachment_schema.py) · [Linux diagnostics](../../../python/src/yeokcham/_attachment_linux.py) · [M2.3B.2 evidence](M2_3B2_QUALIFICATION.md)

## Verification

The first RED run failed on the missing attachment reader. Twenty cases passed after implementation. Two additional RED cases exposed a dangling activation masked by a seal-driven join and an imprecise marker symlink outcome. The claim-driven SQL join and native error mapping resolved both. The focused suite passed **23 cases**. The independent schema comparison matched the original scratch DDL byte for byte. A separate subprocess was killed during actual SQLite activation journal sync. The reader refused with `RecoveryRequired` and the database and journal hashes stayed exact.

The starting regression passed **601 cases**. The final regression passed **624 cases** with zero failures, errors or skips and **553 Hypothesis examples across 17 properties**. All 30 retained native cases, N01–N15 reference groups, and both M2.3B.2 attachment probes passed. Ruff lint and format checks, strict mypy, documentation links and whitespace checks passed.

Verification used CPython 3.14.8 and exact linked SQLite 3.54.0 on x86-64 Linux 7.2.15 with glibc 2.44 and local noatime Btrfs `/home`. Fixtures came from the retained native reference and lived outside the checkout. Boot and mount differences were simulated in the focused tests. A separate unprivileged private mount namespace independently confirmed mount-ID refusal and continued read access to the original Save and draft. Actual host reboot, remount, and physical power-loss durability remain unqualified.

Set `PY` to the admitted test interpreter and `SCRATCH` to an external directory below the qualified `/home` mount. For the retained native suites, use a separate tmpfs for their second device.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
"$PY" -m pytest -p no:cacheprovider python/tests/test_attachment_reader.py --basetemp="$SCRATCH/focused"
"$PY" -m pytest -p no:cacheprovider python/tests --basetemp="$SCRATCH/full" --hypothesis-show-statistics --junitxml="$SCRATCH/full.xml"
ruff check --no-cache python/src python/tests
ruff format --check --no-cache python/src python/tests
mypy --strict --cache-dir "$SCRATCH/mypy" python/src
make docs-check
git diff --check
git diff --cached --check
```

The sdist and wheel built from a disposable source copy using a locally available build backend. A fresh virtual environment installed the wheel offline and independently read recorded activation, native placement, an original Save request, and its draft from a fresh reference store. [Reader tests](../../../python/tests/test_attachment_reader.py) · [Native and fault reproduction](M2_3B2_QUALIFICATION.md#reproduction-and-regression)

Starting and final HEAD were `86bfa4ad1ae8e22d29105c94cc178d8dfd945a1d`. Staged entries and the index hash matched. All 631 pre-existing file modes matched and 630 file hashes matched. The remaining file is the scoped detached FORMAT-prefix change. All three pre-existing untracked M2.3B.2 files kept their exact bytes.

## Remaining writer gate

An instrumented run killed the provisioning process immediately after publication, appended a raw activation row, then retried with the original token. The prototype returned success with zero observed parent fsyncs on retry. The new reader correctly reported recorded activation and matching placement as independent facts for this case. A separate scratch recheck held the Space lock, verified the exact sealed empty image, synced both bound parents, and rechecked the live image. The changed-image case refused before any retry sync and retained the unexpected file. Both cases left the original SQL bytes intact.

Use this counterexample as the first RED for the writer. Qualify writable admission for the exact fresh profile and fence rollback recovery with the existing metadata lease. An authorized original-token retry must establish the complete installed pre-activation image, sync both parents and recheck the slot and SQL before acknowledging durable attachment. If the exact image or prior trusted activation cannot be established, preserve the observed work and return a typed refusal. Fault writable admission, both parent flushes and SQL COMMIT before enabling the fresh-store publisher. Production observation integration, ordinary filesystem application and the historical OCaml copy-out issue remain separately gated.
