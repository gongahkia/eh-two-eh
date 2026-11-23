# Verified copy-out cleanup, explicit Recovery and the local CLI

The local V2 profile now supports copy-out from the original Plan through Done, owned-locator cleanup and explicitly confirmed Recovery. Start from a fresh `attached-copy-out-recovery-v1` store. The cleanup-only profile is `attached-copy-out-cleanup-v1`. Historical profiles keep their own schema and entry points.

The starting checkout was `da65ef4`. Cleanup was implemented in `279087e` and `3949940`. `afc852a` preserves the substituted-root refusal classification. `734189d` introduces Recovery, `1821972` adds durability checks before native operations and `413b7ed` adds the local CLI. `f6227d6` and `d463bb2` cover the historical fixtures and journal-sync interruptions.

[Cleanup API](../../../python/src/yeokcham/copy_out_cleanup_store.py) · [Recovery API](../../../python/src/yeokcham/copy_out_recovery_store.py) · [CLI](../../../python/src/yeokcham/cli.py) · [D4 native order](../D4_BLOCKER_RESOLUTION.md#82-exact-durable-facts-and-native-order)

## Copy-out cleanup

After Done, `clean_copy_out` takes the original key and Plan identity. It seals the observed SQLite receipt before any move, checks the exact installed root, destination parent and original staging identities, then verifies the locator directory has only the expected marker with its original native key and bytes. An exclusive directory-relative move removes the locator from the output and retains it in the private `staging/copy-out/locator-<token>` slot. Both parents are synced and the exact post-pair is checked before the cleanup receipt commits. Retaining the locator provides an independent durable witness for retry.

If the locator, slot or output is missing, substituted or occupied unexpectedly, cleanup returns a deferred result and keeps Done. A retry must verify either the exact original locator or the exact privately retained locator and absent output control name. A cleanup receipt replays historically. The operation touches only the locator namespace, so ordinary output edits after Materialized remain intact. Directory-relative rechecks detect sampled interference. Same-user interference can occur between check and rename. When post-verification finds an unexpected moved object, the private slot preserves it and cleanup defers. Private reclamation has its own future ownership gate.

## Explicit Recovery

`prepare_copy_out_recovery` records an immutable preview for the original paused operation. It binds the next generation, the origin phase, the intended qualified placement and the evidence appropriate to that phase. Use `destination=` to select an explicitly supplied path for an installed tree. The original root, marker, stage pair and chosen parent must verify. Missing roots, substitutes and copied markers refuse. Absent-only publication from a private stage remains bound to the original Plan path.

`recover_copy_out` takes the exact preview identity. It resamples the preview before recording confirmation, seals an existing confirmation on retry, and then verifies or resumes the original operation. The original stage can move only after confirmation and only by exclusive publication. An installed tree is verified and synced when the pause predates Materialized. A result pause checks the bound placement and retained State while preserving later contents. A completion pause only needs the retained closure. Since the result was already durable by that phase, cleanup may independently defer if the location later changes.

The final transaction commits every missing phase receipt and transfers the root to Done. Historical pause rows, intents, confirmations, exact Save occurrence and attempt associations remain retained. The Recovery receipt carries the selected placement. The original Plan and its historical destination spelling remain the authority for the original request. For explicitly recovered relocation, cleanup uses the verified new placement.

If a newer observation is needed, use `after=` with the last generation. A superseded preview cannot authorize a move. A pause remains visible while verification refuses, including when a sole retained input is missing or when changed bytes preclude the exact requested result.

## Local CLI

The Python package exposes `yeokcham-v2` and `python -m yeokcham`. The local commands use the qualified Linux x86-64, noatime Btrfs, CPython 3.14.8 and SQLite 3.54.0 profile. Use absolute paths below the qualified `/home` mount, an unused store path and existing separate parent and staging directories for attachment. Choose a 32-byte repository ID and a 16-byte Space ID in hex. Reuse the original key and exact confirmation after an interruption.

```sh
yeokcham-v2 --store "$store" --repository "$repo" init
yeokcham-v2 --store "$store" --repository "$repo" attach "$space" \
  --parent "$parent" --staging "$staging" --leaf work --key attach --token "$token"
yeokcham-v2 --store "$store" --repository "$repo" save "$space" --key save-1
yeokcham-v2 --store "$store" --repository "$repo" history "$space"
yeokcham-v2 --store "$store" --repository "$repo" restore-plan "$space" \
  --key restore-1 --save "$sequence"
yeokcham-v2 --store "$store" --repository "$repo" restore "$space" \
  --key restore-1 --confirm "$staged_plan"
yeokcham-v2 --store "$store" --repository "$repo" copy-out-plan "$space" \
  --key export-1 --save "$sequence" --destination "$destination"
yeokcham-v2 --store "$store" --repository "$repo" copy-out "$space" \
  --key export-1 --plan "$copy_plan"
```

Restore plans return the exact confirmation and affected paths. `restore` drives the acknowledged actions through Switched and Done. `restore-status` reports current progress and any pause. The additional in-place restore Recovery controls are available through the existing typed Python API.

`copy-out-status` reports the recorded phase. For a durable pause, run `copy-out-recovery-plan` with the same Space, key and Plan, optionally giving `--destination` for a relocated output. Then pass the returned `confirm` identity to `copy-out-recover --confirm` with the same original inputs. `copy-out-cleanup` independently retries deferred cleanup after Done. The CLI emits JSON, including a reason when cleanup defers.

### Agent handoff and restore Recovery

Use the same explicit store and repository for every command. Add
`--profile managed` to the prefix when the store was initialized with that
profile. Each writer uses its own Space. A Save receipt gives the exact Save
number and State identity to hand to another agent along with the Space ID.

```sh
yc() { yeokcham-v2 --store "$store" --repository "$repo" "$@"; }
yc space-list --limit 100
yc status "$space"
yc history "$space"
yc diff "$space" --from-save "$base" --to-save "$handoff"
yc copy-out-plan "$space" --save "$handoff" --key "$export_key" \
  --destination "$unused_path"
yc copy-out "$space" --key "$export_key" --plan "$plan_from_preview"
```

Use `--to-space` to compare Saves in separate Spaces. Continue a Space-list
page with `--after` and a diff page with the returned
`next_after_path_hex` as `--after-path-hex`. Each diff entry has a raw
`path_hex` alongside its display path. `status` reports the durable cursor
and current attachment placement. It leaves `working_state` as `unknown`.

When `status` reports a paused restore, use its original `key_hex` and
`serial`. If the original intent can be retried with the exact verified
inputs, run `restore-resume "$space" --key-hex "$key_hex" --serial "$serial"`.
To preserve current files or restore the recorded safety State, request a
new Recovery preview, inspect it, and confirm its exact identity.

```sh
yc restore-recovery-plan "$space" --key-hex "$key_hex" --serial "$serial" \
  --mode keep-current
yc restore-recover "$space" --key-hex "$key_hex" --serial "$serial" \
  --confirm "$confirmation_from_preview"
```

Use `--mode restore-safety` for the other Recovery choice. On a lost
response, retry with the same key, serial and confirmation. Commands emit
one JSON record on success. Operational refusals report `error` and `code`
on stderr. A recorded restore pause reports its JSON phase and returns
nonzero. Argument syntax errors use the command's usage output.

`history-verify "$space"` verifies the contents of a bounded page of retained
Saves. Continue at `next_after` and compare `version` across pages if the
audit needs a consistent Space history. The command reports local object
availability. Archive coverage and physical Recovery staging require
their own verification.

## Linux/Btrfs qualification and historical isolation

All 1,280 collected Python cases passed with exact testcase coverage and zero failures, errors or skips in the final receipts. This includes 1,242 predecessors and 38 new cases across cleanup, Recovery, the historical asset fixture and the CLI. The installed wheel passed 13 cases. Its console script also completed init, attach, Save and history on a disposable store. The sdist and installed wheel matched all 103 Python source files. All 30 predecessor schema files matched the starting checkout. Ruff lint and format, strict mypy, frozen operation vectors, the ownership control probe, documentation links and whitespace checks passed.

Runtime admission passed on Linux x86-64 `7.2.15-1-omarchy`, glibc 2.44 and local noatime Btrfs `/home`, with CPython 3.14.8 and the exact qualified SQLite 3.54.0 build. Fixtures and logs are outside the checkout at `/home/gongahkia/yc33`. The primary receipts are the 49 predecessor XML files listed in `qualification-summary.json` and `journal.xml`, `cli2.xml` and `ex2.xml`. `wheel.xml`, `console-smoke.jsonl`, `schema-runtime.json` and `package-fidelity.json` record the additional checks.

An early predecessor run exposed a changed refusal code for a substituted root. Checking the root identity before its permissions restored the expected classification. Early Recovery and historical runs caught test assertions that expected no pause or expected Materialized pins before that phase. The CLI preview initially called the action decoder with the wrong signature. The corrected code and assertions passed the final runs. The earlier logs remain available beside their replacements.

| Matrix | Applicable evidence |
| --- | --- |
| N01 and N08–N09 | Stage, Prepared, Applying and publication fixtures exercise exact retry, independent contenders, native no-replace and the installed post-pair. Recovery adds durable confirmation and a verified pre/post choice under the original operation. |
| N02–N06 | The private in-place executor covers exchange, partial application, old descriptors, later edits and staleness. Copy-out changes no displaced original. Shared accepted-head execution is an M5 gate. [Private executor evidence](M2_3B26_RESTORE_EXECUTOR_QUALIFICATION.md#n01n15-results) |
| N07 | Result, Done, cleanup and Recovery fixtures exercise lost responses and later work while retaining the exact Save, original receipts and one root owner. |
| N10–N12 | Plan, publication and relocated Recovery fixtures exercise rebound parents, copied or substituted markers, explicit relocated selection, attachment/storage exclusions and occupied or empty destinations. The CLI exercises refusal from its normal entry point. |
| N13–N14 | Materialized verifies complete State, accepts exact content with benign metadata differences and refuses preserved-mtime byte changes. Rich and historical fixtures compare raw names, binary data, executable modes, directories and symlink targets against independent inventories. |
| N15 | Prior fixtures cover native fsync faults and SQLite I/O and capacity errors. Cleanup and Recovery add process death before and after confirmation, the native move, parent sync and the receipt commit, including SQLite journal sync. |

The historical asset case now runs through the full V2 copy-out path. It exercises both five-Save histories, distinct occurrences of the same State, a fresh single-Save post-rename interruption and a deliberate symlink substitution of the same byte length. Independent inventories compare the retained target, staged and installed bytes and modes. The exact post-pair resumes under the original key. The changed link pauses before Materialized with the original root pinned. An explicitly verified Recovery can resume when the exact owned link is restored; the intervening link remains available in the fixture.

The qualification isolates `BASELINE-COPYOUT-20261116` from the admitted Python Linux/Btrfs path. The Python application uses the qualified raw-link implementation and its own exact installed-State checks. The V1 OCaml issue remains open for V1 and parity claims. [Historical diagnosis](M2_0_COPYOUT_DIAGNOSIS.md) · [D4 disposition](../D4_BLOCKER_RESOLUTION.md#12-recovery-and-baseline-copyout-disposition)

Native Linux tests used disposable fixtures. Production rollout still requires platform and filesystem qualification where applicable, including macOS, case aliases on case-folding filesystems and hardware power-loss/reboot/remount evidence. M5 retains the shared-acceptance executor gate. Old-store migration remains a separate explicit transition. OCaml full CI remains unverified on this host because the OCaml toolchain is unavailable.
