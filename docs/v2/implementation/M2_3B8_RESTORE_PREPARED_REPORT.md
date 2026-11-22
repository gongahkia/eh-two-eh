# M2.3B.8 verified restore staging and Prepared

The fresh `attached-prepared-v1` profile admits a generation-zero restore through Prepared. The writer verifies and syncs private target material, records the native identity of every live original in scope, and binds each displaced original to the slot reserved for its later move. At Prepared, those originals still occupy their original paths. The exact working State remains pinned with the target and baseline as independent byte-level recovery evidence.

## Workflow

1. Record the restore intent, start its operation and retain a working checkpoint. Call `stage_restore(space, key=..., capture_key=..., expected_serial=...)` at the matching pending serial. The writer checks the exact Save and attachment context, verifies that private storage stays outside the attachment, and independently verifies the target, baseline and working State closures. It builds nonoverlapping actions in raw path order. Actions add an absent node, exchange a node with a verified postimage, or move an original to an empty retained slot. Directories that remain directories are compared through their children. A changed directory image covers the full subtree and its descendants.
2. The writer creates a private candidate, writes target files and symlink targets without following links, syncs regular files and directories, and reads back the entire candidate. It independently observes the attached Space. The Plan, Observation and Actions bind the checkpoint to the exact boot and mount, live parent and original inode identities, private stage parent, exact State references and intended slots. SQLite seals that Plan and its inventory before the candidate is renamed without replacement to `staging/restore/<operation>/0`.
3. Call `prepare_restore(space, key=..., plan=..., expected_serial=...)` with the original restore key and exact staged Plan identity. The writer resolves incomplete private publication by recorded key and generation identity. It rechecks live and staged pre-pairs, State closures and durability, then commits the immutable Prepared owner and event in one SQLite transaction. A safety Save sequence is reserved only when the observed work differs from the original baseline. This advances the allocator while preserving the cursor and version.
4. `inspect_staged` and `inspect_prepared` return historical facts. `verify_prepared` and `inspect_recovery` independently test the current physical evidence. The original keys replay a committed result after a lost reply. A new transition uses the current pending serial. After pause and retry, an already sealed Plan can enter Prepared at the new serial if the exact context and native evidence still match.

Only one Prepared restore can own a Space. Ordinary Save writes in that Space are blocked while it is owned, and historical Save replay and unrelated Spaces remain available. Process death before the stage seal may leave a private candidate without a Plan. Retry creates a new candidate and preserves the earlier one. Death after the stage seal can leave either the recorded candidate or the canonical generation, both resolved by exact recorded identity. Foreign or ambiguous occupants require recovery.

This qualification covers Linux x86-64 on the admitted local noatime Btrfs mount, generation zero, and M2.1 scope and declared bounds. It verifies canonical file bytes, executable mode, symlink target bytes and directory contents. Aliased originals and unsupported scopes refuse. The profile ends at Prepared and retains staged inputs and reserved slots indefinitely. Moving an original into its slot belongs to Applying, where explicit confirmation, fresh native classification, qualified mutation and post-pair proof are still required. Existing stores use their matching profiles.

[Prepared API](../../../python/src/yeokcham/restore_prepared_store.py) · [Native stage](../../../python/src/yeokcham/restore_stage.py) · [Plan controls](../../../python/src/yeokcham/restore_staged_plan.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Verification

All 18 focused tests passed. They checked staged bytes and modes, the original live inodes and symlink bytes, vacant and occupied retained slots, same-byte inode substitution, aliased originals, unsafe stage permissions, stage mutation during a live survey, a staged file sync failure, and a store relocated under the worktree's excluded `.git`. SQLite checks covered Space exclusivity, independent Saves in a different Space, exact event ownership, and cursor and allocator behavior. Four process kills checked the boundaries before and after the stage seal, during Prepared journal sync, and after Prepared commit before the reply. [Staging evidence tests](../../../python/tests/test_restore_staging_evidence.py) · [Prepared and interruption tests](../../../python/tests/test_restore_prepared_store.py)

The full regression passed 718 Python tests with zero failures, errors or skips, including 553 Hypothesis examples across 17 properties. Ruff lint and formatting, strict mypy, documentation links, all nine retained control vectors, and the ownership probe passed.

An isolated sdist and wheel built successfully. The installed wheel exercised profile admission, Prepared replay and independent verification after the canonical stage moved. A separate installed-wheel process died partway through writing a staged file. The partial candidate and live original remained in place, the stage and Prepared rows were absent, and retry under the original keys produced a verified new stage. The five predecessor schema hashes matched the starting commit. All 634 original tracked modes, 625 original tracked files and 25 ignored file hashes matched.

Run on the admitted CPython 3.14.8 and SQLite 3.54.0 profile with `SCRATCH` outside the checkout on the qualified mount.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
"$TEST_PYTHON" -m pytest -p no:cacheprovider python/tests \
  --basetemp="$SCRATCH/full" --hypothesis-show-statistics --junitxml="$SCRATCH/full.xml"
"$TEST_PYTHON" -B python/tests/native_qualification/operation_vectors.py
"$TEST_PYTHON" -B python/tests/native_qualification/ownership_control_probe.py
ruff check --no-cache python/src python/tests
ruff format --check --no-cache python/src python/tests
mypy --strict --cache-dir "$SCRATCH/mypy" python/src
make docs-check
git diff --check
```
