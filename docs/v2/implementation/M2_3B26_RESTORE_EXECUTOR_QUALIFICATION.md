# M2.3B.26 Private restore executor qualification

The current `attached-restore-partial-recovery-v1` executor passed the applicable private restore checks on Linux x86-64 Btrfs. All 15 frozen reference cases passed. Shared acceptance, absent-destination copy-out and explicit relocation still have executor gates. The attachment checks below exercise related native admission and recovery behavior in the existing writer.

[Original N01–N15 matrix](../m0/M0_SAFETY_AND_TRANCHE_GATES.md#concrete-m2-recovery-and-copy-out-tests) · [Prior field mapping](M2_3A_MIGRATION_QUALIFICATION.md#n01n15-evidence-and-consumer-gates)

## N01–N15 results

The executor tests drive the public store methods. Independent filesystem checks use raw directory entries, file bytes, symlink targets, mode bits and device/inode pairs. Read-only SQLite connections inspect the original key, serials, phase, cursor, Saves, pins and active owner. The content verifier reads pinned objects directly from disk for the preservation checks. The reference runner separately exercises native operations and scratch SQL from the frozen matrix.

| Gate | Executor evidence | Remaining part of frozen case |
| --- | --- | --- |
| N01 | Death after Prepared leaves original and staged target at their original inodes. Retry finds Prepared. Prewrite cancellation preserves both sides and the SQL pins. | |
| N02 | Death after exchange leaves the old serial and live target/retained original pair. The original serial acknowledges it once and replays that proof. | |
| N03 | Two paths show one post-pair and one pre-pair after death. Ordinary Save refuses while the Space is owned. Retry acknowledges the first move and then advances the second. | |
| N04 | Changed live bytes pause before Materialized. Explicit Keep current files preserves the changed live bytes, the retained original and the pinned target through Done. | |
| N05 | A descriptor opened before the move writes into the retained original. Inode, size and restored mtime match. The byte check pauses and confirmed recovery preserves both the changed retained bytes and the previously pinned original. | |
| N06 | A changed private Space version after Materialized blocks publication and leaves the later live edit, original slot and target pin available. | Stale **shared accepted head** with a real acceptance executor. |
| N07 | A killed Switch response replays one Save selection under the original key. Done transfers the pins and releases the Space while the later live edit and retained original survive. | |
| N08 | Real attachment contenders in separate stores admit one destination owner and preserve the loser's stage. The reference probe also runs both contender orders. | Concurrent **copy-out** destination claims and case-alias behavior. |
| N09 | The attached writer reopens an exclusive publication after process death on the original token. The reference probe checks that the complete target fixture is exposed before acknowledgment. | Recovery and changed-byte refusal for a published **copy-out** tree under its own intent. |
| N10 | A relocated restored root and a foreign replacement with a copied marker both survive. Materialized refuses and keeps the Space owned. | Explicit relocated-path readmission, including for copy-out. |
| N11 | Restore refuses the substituted root with copied marker. The regressions cover symlink/native placement and store overlap. The reference probe adds same-device bind aliases, ancestry substitution and cross-mount refusal. | Copy-out overlap, marker and destination rules in its own executor. |
| N12 | With a descriptor held open, attachment refuses an existing empty root before a claim or mutation. An absent sibling qualifies separately. | Existing-empty versus absent at the **copy-out** entry point. |
| N13 | Exact bytes with changed mtime reach Materialized. Equal-size replacement bytes at the same inode and mtime pause. | |
| N14 | File-to-directory replacement, retained deletion, untracked work, raw names and symlinks, executable mode, an empty directory and a payload over 1 MiB survive exact checks. Unsupported ignore rules refuse before staging. | |
| N15 | Injected object-write ENOSPC after rename preserves the real pair and owner. SQLite sync I/O errors and full writes at Prepared, action acknowledgment, Materialized, Switched and Done preserve the preceding SQL facts. The original serial retries each boundary. Existing regression cuts cover stage and parent sync, interrupted recovery and terminal retention. The reference probe also hits real ENOSPC in a bounded private tmpfs. | Capacity and sync behavior at future copy-out and shared-acceptance boundaries. Physical power-loss and reboot/remount qualification remain separate. |

[Executor qualification tests](../../../python/tests/test_restore_executor_qualification.py) · [Reference runner](../../../python/tests/restore_qualification/recovery_probe.py) · [Attachment controls](../../../python/tests/test_attachment_writer.py)

## Historical symlink case

The historical benchmark generator reproduces the exact `asset-8192-8` manifest SHA-256 `969a9861f211bda77efa5d74158ff60bb11ce322c063ad455ed551e2022d319f` and first State `c12b2f7fbfe29e53e4accdf369c4c02b1edf44c2f431bcd9a8b3dfb0079089f3`. Each five-node linear and branching history restores every recorded Save. The branching case also selects the repeated State through its distinct Save occurrence. The fresh one-Save sample is killed just after the symlink exchange and resumes under the same key and serial. Independent reads check the exact staged and installed target, the displaced link bytes, the native identities, and the whole fixture manifest. A deliberately changed, equal-length installed symlink pauses before Materialized.

These cases passed with Btrfs scratch and with tmpfs scratch under `PYTHONMALLOC=debug`. The attached stores and live trees were on qualified Btrfs in both runs. Python reads raw bytes with `os.readlink(b"", dir_fd=pin)` and includes them in full-content verification. The historical trace showed the OCaml verifier receiving a corrupt result after its allocator moved the source buffer. A fresh run of the hash-verified archived test passed in both shapes using the historical TMPDIR spelling. The earlier reproduced failures and runtime trace remain the diagnostic evidence. `BASELINE-COPYOUT-20261116` remains open for the old runtime. The private Python result supplies evidence for isolation, while production copy-out and the formal rollout decision retain their own gates.

[Python fixture tests](../../../python/tests/test_restore_symlink_qualification.py) · [Historical diagnosis](M2_0_COPYOUT_DIAGNOSIS.md) · [Python symlink observation](../../../python/src/yeokcham/observation.py)

## Reproduce

All 958 predecessor regression cases and all 27 new cases passed, with zero failures or skips in those runs. The three historical fixture cases also passed in the separate tmpfs and debug allocator run. Ruff lint and formatting, strict mypy, the frozen operation vectors, the ownership probe and documentation links passed.

Use an admitted Linux x86-64 Btrfs host and qualified interpreter. The run used CPython 3.14.8 and SQLite 3.54.0. Set `BTRFS_FIXTURES`, `TMPFS_FIXTURES` and `SCRATCH` to new external directories. Keep the Btrfs fixture path short enough for the regression suite's Unix sockets.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
cc -std=c11 -O2 -Wall -Wextra -Werror -fPIC -shared \
  python/tests/native_qualification/probe_linux.c -o "$SCRATCH/native-probe.so"
"$TEST_PYTHON" -B python/tests/restore_qualification/recovery_probe.py \
  "$SCRATCH/native-probe.so" "$BTRFS_FIXTURES" "$TMPFS_FIXTURES"
TMPDIR="$BTRFS_FIXTURES" "$TEST_PYTHON" -m pytest -p no:cacheprovider python/tests \
  --basetemp="$BTRFS_FIXTURES/full"
TMPDIR="$TMPFS_FIXTURES" PYTHONMALLOC=debug DUNE_JOBS=1 \
  "$TEST_PYTHON" -m pytest -p no:cacheprovider python/tests/test_restore_symlink_qualification.py \
  --basetemp="$BTRFS_FIXTURES/symlink-debug"
ruff check --no-cache python/src python/tests
ruff format --check --no-cache python/src python/tests
mypy --strict --cache-dir "$SCRATCH/mypy" python/src
make docs-check
git diff --check
```
