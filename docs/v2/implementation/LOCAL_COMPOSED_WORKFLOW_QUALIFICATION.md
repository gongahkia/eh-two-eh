# Composed local workflow and medium restore qualification

## Exact selection

The existing `workflow-status` command previews a selection when given
repeated `--select RECORD` arguments. A Ready preview reports the exact
parent revision and State, sorted selection IDs, the result State and changed
paths. A conflict reports the affected paths. Supply both `--epoch` and
`--author` to get the signing bytes for a Ready composition. An external
provider signs those exact bytes. Supply the intent file and detached
signature to the existing `workflow-accept` command, with the usual
original request key. The same command also accepts an assembled signed
envelope.

Fresh `reference-workflow` stores support atomic composition of independent
Topics directly based on the current accepted State. Commit reauthenticates
the selected candidate records and verifies the exact normalized result under
the current authority and branch. The selected records, result and new
accepted revision commit together. Older stores retain their existing
formats and direct acceptance. Composed acceptance with required review,
evolved revisions, other accepted bases and repository reconciliation remain
qualification cases.

The three-Space fixture used the CLI to Save, reserve, publish, offer and
receive exact revisions from independent signers. A compatible pair merged
at the same file, the overlapping pair reported its conflict, and private
sender and receiver files survived. The fixture rejected an invalid
signature and checked SQL and the accepted head after SIGKILL before and
after COMMIT. The original key replayed the exact result.
[Composition fixture](../../../python/tests/test_reference_composition.py)

## Save and in-place restore

The 10,000-file, 100 MiB managed watcher fixture made twelve stable edits
and checked each acknowledged State against an independently constructed
identity. On Linux x86-64 `7.2.15-4-omarchy` with local Btrfs, the repeated-
content fixture measured 5.17 s p95 and 3.91 s median at `c886200`, then
2.89 s p95 and 1.83 s median at `06f786d`. The previous overlapping
qualification measured 9.77 s p95. The all-distinct fixture measured
4.89 s p95 and 3.56 s median at baseline, then 6.79 s p95 and 3.77 s
median with the change. The first post-change distinct Save took 6.79 s.
The eleven following Saves had a 4.20 s nearest-rank p95.
These twelve-sample runs use nearest-rank p95. Raw logs, the exact fixture
and the distinct-content variant are under `/home/gongahkia/yc40-dUIZPG`.
The verifier reuses an immutable content proof within one closure walk
and still charges the full source budget for each path.

The managed rebound profile supports a medium whole-Space observation
when the default bounds are insufficient. The ordinary stage, action and
control budgets still bound the delta. A fresh Btrfs probe restored one
edited file in a 10,000-file, 100 MiB Space. It killed the writer after
the exchange and before sync or acknowledgment. The original Plan
reached Done after reopen and replayed its exact result. The fixture
verified all 10,000 files, the historical Save cursor and the later
unsaved bytes retained in the displaced slot. Plan preparation took
12.29 s and resume took 24.20 s in that run. The current build also
completed and replayed a Prepared Plan persisted by the predecessor
build at `c886200`, using the original default-bound observation and
confirmation.
[Medium restore probe](../../../python/tests/native_qualification/medium_restore_probe.py)

## Agent baseline, review and archive

Git 2.56.0 and Jujutsu 0.45.1 ran the same three edits, conflict and
compatible pair used in the Yeokcham reference fixture. Each left the
accepted revision
unchanged through conflict inspection and kept private scratch files in
their original workspaces. One diagnostic preview sample took 1.250 s via
two Yeokcham CLI invocations, 0.008 s via four Git invocations, and 0.093 s
via five Jujutsu invocations. The timed blocks include local validation.
This sample ran during other qualification. The full agent experiment
still needs representative tasks, matched capture and retirement,
repeated trials, coordinator interruption and operator measurements.
[Peer baselines](../../../python/tests/test_git_handoff_baseline.py)

The signed review fixture replaced the reviewer's device under the same
principal and a successor authority epoch. The retired device was
refused. The replacement resolved the exact earlier blocker and review
frontier, issued a fresh approval and accepted the candidate. The
historical acceptance replayed after the replacement was revoked.
[Device rotation fixture](../../../python/tests/test_review_workflow.py)

An offline recipient recovered a selected old Save and verified its
bytes using the completed encrypted archive, the independently trusted
receipt and the separately held recovery key. Full history readback
still verifies every archived Save State before returning the selected
closure. Fresh-device repository installation, pending-operation
recovery and reclamation require further proof.
[Archive recovery](../../../python/src/yeokcham/archive_receipt.py)

## Production boundaries

The reference implementation is closest to operator-managed peers
whose repository authority is pinned explicitly. The existing offline
offer contains one signed record and its exact State closure. The V2
architecture proposes adapting the earlier HTTPS and missing-object
transport for availability while deriving authority from repository
records. An initial production design still needs the D4 canonical public layouts,
an authenticated bootstrap and native transport, the configured
protected signing provider, and accepted-head reconciliation. Private
backup recovery and repository membership have separate trust roots
and lifecycle decisions. Bare-metal reboot, explicit cross-boot
Recovery of a Prepared restore and changes to active ignore rules
remain open. Packaging and migration remain deferred.
[Exchange architecture](../D2_PYTHON_ARCHITECTURE_RFC.md#122-publication-and-transfer-interface)

## Regression

The final eight pytest receipts account for all 1,370 collected tests
exactly once, with zero failures, errors or skips. One interrupted batch
was rerun in smaller partitions. Ruff lint and formatting, strict mypy,
documentation links and whitespace checks passed. All pre-existing
schema files remain byte-identical. Receipts and the audit are under
`/home/gongahkia/yc40-dUIZPG/regression`.
