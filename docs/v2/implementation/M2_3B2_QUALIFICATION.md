# M2.3B.2 persistent Space attachment qualification

The absent-only protocol passed the restricted native provisioning, observation and cooperative recovery probes. The scratch schema rejected conflicting structural ownership. An independent counterexample showed that an arbitrary SQL writer can make an exact installation appear active before either parent sync. Production profile admission and the trusted activation boundary remain open.

| Gate | Verdict |
| --- | --- |
| ATTACHMENT_CONTROL | PARTIALLY_FROZEN |
| NATIVE_PROVISIONING | QUALIFIED_RESTRICTED |
| ATTACHMENT_SQL_PROFILE | PARTIAL |
| ATTACHED_OBSERVATION | QUALIFIED_RESTRICTED |
| CRASH_RECOVERY | QUALIFIED_RESTRICTED |
| PRODUCTION_ATTACHMENT_READINESS | PARTIALLY_READY |
| EXECUTABLE_RESTORE | BLOCKED |
| V1_TO_V2_MIGRATION | BLOCKED |

[Attachment contract](M2_3B2_ATTACHMENT_CONTRACT.md) · [Prior pending-aware qualification](M2_3B1R_REPORT.md)

## Baseline and test-first evidence

Starting and final HEAD were `86bfa4ad1ae8e22d29105c94cc178d8dfd945a1d`, one commit beyond the reported `6b62b74dae4eccf0695725c9b5fb9aa614da39e9`. The index and worktree started clean. The current commit already contained the version-2 reference writer, its main independent checks, and the descriptor witness. The companion documents complete that work with a supplemental independent fault and authority probe. The 603 tracked and 25 pre-existing ignored files matched the starting SHA-256 and file-mode inventories. The staged index entries matched throughout. The only additions are the two requested documents and one scratch probe. New native binaries, databases, stage directories and logs were created outside the checkout.

RED reproduced the prior locator-only weakness against the older attachment probe. Copying exact marker bytes into a different inode still admitted the root, and the explicit assertion exited 1. The already committed version-2 reference passed its independent corresponding marker replacement test by comparing the original marker inode as well as its bytes. A second RED check against version 2 stopped immediately after publication, verified the native and SQL seal independently, and inserted the structurally correct activation row using raw SQL. The reader returned `ActiveVerified` and the test exited 1 as expected. This is an open authority defect in the scratch reader if the DB is accessible to arbitrary SQL writers. Phase labels and identical handles alone cannot verify sync. [Main reference checks](../../../python/tests/native_qualification/persistent_attachment_checks.py) · [Independent boundary checks](../../../python/tests/native_qualification/persistent_attachment_boundaries.py)

## Canonical, SQL and native evidence

- The exact attachment claim, seal and marker positive vectors matched. Their domain-separated SHA-256 values are `e574df2a4b2a1eb84ccf23848a2fd647958465f8b1d77c0b13ab453c89023c8f`, `50497a698e29a5c0fa14612702c8d04b129d9f627f6e6920160fb8ec8653fc67`, and `0f1c265de1898fb7c9174c1887d04d153ca4483ce1c6cc1d017b407867f1bed7`, respectively. Three malformed marker checks rejected truncation, trailing bytes and the earlier version.
- Ten retained attachment SQL attempts failed on immutability or exact ownership edges. A supplemental independent negative isolated the unique root key with a second Space, different claim, SealId and marker keys. A manually inserted activation pointing only to a staged root reported changed location. The raw activation counterexample after exact installation remains open.
- Twelve retained placement/scope checks covered root and parent relocation, copied root, foreign or empty occupant, changed native scope, symlink, handle refusal, existing-empty refusal and physical overlap. A supplemental root substitution matched both bytes and modes while changing the root, metadata and marker inodes. Retry refused and both trees survived. A separate same-device nested bind mount had identical `st_dev` and `st_ino` and failed constrained traversal with `EXDEV`. The native mount test ran in a disposable unprivileged user and private mount namespace.
- Four same-destination two-process schedules exercised different Spaces in one store and two stores, with each claimant taking its turn first. Same-store slot uniqueness refused the second claim. In both cross-store schedules the sealed loser retained its own pending evidence and stage, with the original live winner intact. Three further external interleavings covered a foreign destination, replacement of the parent after the last path check, and an unexpected child immediately before activation. The parent race left the exact installation in the moved pinned directory. The new parent was empty and retry refused the changed location.
- Six Space checks included competing tokens, wrong key, independent Save while the first claim was pending, and unchanged owning Space history. The earlier Save, cursor, original request, draft and State roots survived before and after attachment. A raw-byte destination round-tripped. The detached opener refused the fresh reference profile with the database bytes unchanged. Existing detached-store APIs passed their separate suite.
- Fourteen observer checks across two fixtures covered a detached reserved-marker refusal, canonical State equality, missing/foreign/copied/modified marker, changed metadata inode, marker symlink, unexpected metadata and an edit during the scan. The mixed tree matched the ordinary observer with executable mode, raw names, binary bytes, an opaque symlink, inert ignore rules, ordinary hidden files and an excluded root `.git`. Effective ignore rules and a nested reserved namespace refused. The observer contract concerns native ownership and canonical content. Production manual Save still has its original entry point and policy.

## Fault matrix

The main reference ran 11 boundary cases using controlled process exits and one application-injected sync error. The supplemental probe ran 11 actual `SIGKILL` cases, including one inside activation COMMIT at rollback-journal sync, plus two separately interposed libc sync failures. These method counts overlap the numbered scenarios below. The supplemental parent process inspected SQL integrity, foreign keys, exact key/token and canonical controls, independent descriptor keys, memberships and marker bytes. It also checked the actual order of successful fsync calls and confirmed that the target syscall reported `EIO`. After a recorded error, ordinary read-only inspection reported exact installed state with durability unknown. A fresh original-token retry verified and re-synced both parents and activated while preserving the original rows.

| # | Boundary | Verified outcome |
| --- | --- | --- |
| 01 | Before claim COMMIT | No durable intent or filesystem tree. Retry may claim an eligible absent slot. |
| 02 | Claim COMMIT before staging | Exact Pending key, token and State. Both slots absent. |
| 03 | After exclusive stage creation | Empty private stage and Pending claim. Retry retains the incomplete stage and refuses. |
| 04 | After marker creation before fsync | Marker bytes visible in the private stage. No successful marker sync or durable seal. |
| 05 | Complete staged hierarchy synced | Exact staged marker and directory sync trace, but a process killed before seal COMMIT left the stage incomplete for recovery. |
| 06 | Before no-replace publication | Exact sealed stage and absent destination. Original retry can publish once. |
| 07 | Publication before parent fsync | Exact installed root and absent stage, Pending SQL, unknown durability. |
| 08 | Parent fsync fails | Libc-injected `EIO` at each parent independently. Installed material retained and activation absent. |
| 09 | Both parents synced before activation | Independent successful sync trace, installed evidence and Pending SQL. Reopen alone carries no flush receipt. |
| 10 | Activation rolls back | Death before COMMIT and at actual journal sync inside COMMIT each left the exact installation and no activation after SQLite reopen. |
| 11 | Activation COMMIT succeeds, response lost | Existing exact active row and native evidence survive `SIGKILL`. Original retry reports the same authority. |
| 12 | Parent/root renamed before retry | Changed location and preserved native root. No retargeting. |
| 13 | Marker copied elsewhere | Matching bytes on a different marker or root inode refuse. |
| 14 | Installed root modified after publication | Additional ordinary bytes refuse Pending activation and remain in place. |
| 15 | Unexpected child immediately before activation | Pending claim retained, no active row and unexpected child preserved. |
| 16 | Root replaced with identical bytes | Recreating the marker and empty image under a new root fails native comparison. |
| 17 | Boot/mount changes at reopen | Simulated mismatches return `RecoveryRequired`. Actual bind traversal refusal is separate native kernel evidence. |
| 18 | Two processes race | One destination owner in each of four schedules. Cross-store losers retain both a Pending claim and private stage. |
| 19 | Unrelated Space Saves | The unrelated Space committed while the claimant was paused outside SQL. Owning Space history remained exact. |
| 20 | Reopen with pending/uncertain evidence | Read-only classification and original-token retry verified. Retry flushes exact installed data again. A different key or token refuses. |

`SIGKILL` qualification is for process death. Actual reboot, host remount, physical power loss, hardware flush failure, exhaustive inode-reuse stress, hostile changes to trusted staging/store directories, atomic location-conditional rename, existing-directory adoption and relocation were outside the tested conditions. A native handle refusal was injected at the descriptor proof boundary. Under boot or mount mismatch the original proof remains historical and attachment operations fail closed. A dedicated attached-profile historical reader and production database admission with journal fencing remain unqualified.

## Reproduction and regression

The host was Linux x86-64 `7.2.15-1-omarchy`, local noatime Btrfs `/home`, CPython 3.14.8 and linked SQLite 3.54.0. Set `TEST_PYTHON` to the admitted interpreter with pytest and Hypothesis, `RUFF` to the environment's Ruff executable, `SCRATCH` to a fresh external tmpfs directory and `BTRFS_FIXTURES` to a fresh external private `/home` directory. Use separate empty fixture subdirectories for native and recovery suites. The historical and current marker readers use different C helpers.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
q=python/tests/native_qualification
cc -O2 -Wall -Wextra -Werror -shared -fPIC "$q/probe_linux.c" -o "$SCRATCH/native.so"
cc -O2 -Wall -Wextra -Werror "$q/operation_handle_probe.c" -o "$SCRATCH/handle"
cc -O2 -Wall -Wextra -Werror "$q/attachment_descriptor_probe.c" -o "$SCRATCH/descriptor"
# RED commands are expected to exit 1 with the specifically documented assertions.
"$TEST_PYTHON" -B "$q/persistent_attachment_checks.py" red "$BTRFS_FIXTURES" "$SCRATCH/native.so" "$SCRATCH/handle"
"$TEST_PYTHON" -B "$q/persistent_attachment_boundaries.py" red-sql "$BTRFS_FIXTURES" "$SCRATCH/native.so" "$SCRATCH/descriptor"
"$TEST_PYTHON" -B "$q/persistent_attachment_checks.py" exercise "$BTRFS_FIXTURES" "$SCRATCH/native.so" "$SCRATCH/descriptor"
"$TEST_PYTHON" -B "$q/persistent_attachment_boundaries.py" verify "$BTRFS_FIXTURES" "$SCRATCH/native.so" "$SCRATCH/descriptor"
mkdir "$BTRFS_FIXTURES/native" "$BTRFS_FIXTURES/recovery"
"$TEST_PYTHON" -B "$q/native_probe.py" "$SCRATCH/native.so" "$BTRFS_FIXTURES/native" "$SCRATCH"
"$TEST_PYTHON" -B python/tests/restore_qualification/recovery_probe.py "$SCRATCH/native.so" "$BTRFS_FIXTURES/recovery" "$SCRATCH"
"$TEST_PYTHON" -m pytest -p no:cacheprovider python/tests/test_detached_store.py --basetemp="$BTRFS_FIXTURES/detached"
"$TEST_PYTHON" -m pytest -p no:cacheprovider python/tests --basetemp="$BTRFS_FIXTURES/full" --hypothesis-show-statistics --junitxml="$SCRATCH/full.xml"
"$RUFF" check --no-cache "$q"/persistent_attachment*.py
"$RUFF" format --check --no-cache "$q"/persistent_attachment*.py
python3 -B tools/check_doc_links.py
git diff --check
git diff --cached --check
```

The separate detached suite passed 27 tests. The full suite passed 601 tests, with 553 Hypothesis examples across 17 properties and zero failures, errors or skips. All 30 retained native cases and all 15 N01–N15 reference groups passed, including N08–N12 and N15. The older attachment probe passed its 18 checks. Pending ownership passed 22 SQL negatives and ten process scenarios. The prior fresh-v2, v1 archive, operation SQL and private control probes passed. The nine retained private-control vectors matched. Ruff lint and formatting, documentation links, Git diff checks and separate whitespace checks on all three untracked deliverables passed. The retained recovery groups are reference oracles. They confer no executor readiness or isolation from the historical copy-out defect. [Prior native and retained probe commands](M2_3A1_QUALIFICATION.md#reproduction-and-results) · [Pending probe command](M2_3B1R_REPORT.md#verification) · [Historical copy-out diagnosis](M2_0_COPYOUT_DIAGNOSIS.md)

## Smallest next separately authorized tranche

Implement and qualify a read-only attachment admission boundary first. Its independently usable subset is typed control parsing, exact immutable SQL projection and descriptor-verified ownership diagnostics for the new fresh profile, with durable activation reported only as historical evidence until trusted writer admission is established. Require known-profile refusal, descriptor-bound database and FORMAT admission, journal handling, bounded decoding, and independent Save/draft inspection after native mismatch. Keep physical provisioning and manual Save integration gated until that reader and the activation authority contract pass negative tests. The existing detached profile needs no upgrade for this subset.

**M2.3B.2 attachment qualification completed to the extent verified. No production attachment, restore executor or migration was authorized.**
