# M2.2 restore preview and recovery qualification

| Gate | Verdict |
| --- | --- |
| Restore preview | PASS for exact in-place advisory comparison under M2.1 |
| Native action contract | PARTIAL. Logical safety and recovery rules are specified for review. Canonical native controls, durable schema and migration decisions remain open. |
| Production filesystem executor readiness | M2_3_BLOCKED |
| Physical power-loss qualification | Unqualified |

Starting HEAD was `9b83ee4dc7f9fe49a2b062c3586f0e960a88ea0c` on a clean
`main...origin/main`. It included the externally committed M2.1 delivery.
The verified host used Linux `7.2.15-1-omarchy` x86-64, glibc 2.44,
CPython 3.14.8, local noatime Btrfs /@home, tmpfs scratch and the exact
M1b-admitted SQLite 3.54.0 Unix VFS. No other platform or filesystem is
qualified for production observation or storage by this run.
[Action contract](M2_2_ACTION_CONTRACT.md) · [M2.1 report](M2_1_REPORT.md)

## Read-only preview

[preview_restore](../../../python/src/yeokcham/restore_preview.py) accepts
a previously admitted store handle, exact RepositoryId, WorkspaceId, raw
root, target CaptureId and SnapshotId, expected WorkspaceState, mode, policy
and limits. In-place preview under `PreviewPolicy.M2_1` is the supported
combination. Copy-out mode returns `UnsupportedMode`.

The returned `RestorePreview` identifies the target, current and committed
baseline States, cursor expectation, policy, and checked native ancestry
and interval. Its sorted `PathChange` rows contain verified before/after
descriptors, exact change types, the closest affected ancestor, and whether
displaced work is recorded, uncaptured or untracked. A row beneath a
structural removal or conversion keeps its own closure evidence and its
containing path. `complete` and `blocked` both describe a completed
comparison. The second exposes one or more typed obstructions. Missing
or corrupt content, stale expectations, incompatible mode or observation
failures give `PreviewRefused` with no speculative diff.

The preview reuses the [private store](../../../python/src/yeokcham/private_store.py)
for the exact historical lookup. Its shared lock path opens existing lock
files read-only and passes a real SQLite read-only URI. A short read
transaction binds the expected cursor and target row. It closes before
retained traversal. Publication protection ends before native observation.
The final cursor read detects an intervening Save. Tests verified unchanged
durable database bytes, rows, lock names and ordinary source data. A
separate actual SQLite rollback-journal fixture returned `RecoveryRequired`
while both database and journal stayed byte-identical. The preview never
uses a recovery-capable connection to speed up comparison.
[SQLite read-only URI](https://sqlite.org/uri.html)

The retained-content verifier uses byte-bounded object reads and checks
the full canonical closure before identity comparison, including chunk
contents. The [observer](../../../python/src/yeokcham/observation.py)
still owns byte names, native stability, filesystem checks and detached
snapshot verification. It now returns the checked ancestor identities.
The stable root descriptor and matching M1b IDs describe independent native
and history evidence. A preview has no retained operation ID, executable
plan, write authority or promise of freshness.

Untracked paths that would be displaced are obstructions, and included
modified paths are reported as uncaptured. A target use of excluded root
`.git` becomes an obstruction with unobserved live contents. Existing
effective ignore rules make observation incomplete, so individual ignored
entries cannot be enumerated under the current policy. Unrepresentable
retained names, reserved metadata paths, invalid symlink targets and
unsupported target ignore rules block the output. The scratch Btrfs host
accepted 4095-byte symlink targets and refused 4096 bytes. The preview
does not offer staging, restoration, copy-out or arbitrary attachment.

## TDD and Python verification

- RED collected 29 tests and all failed with the preview module absent.
  The existing disposable store and observation fixtures could be
  constructed.
- The first GREEN attempt had 24 passes and five fixture failures.
  Corrections distinguished durable SQLite opens from ephemeral in-memory
  schema validation, gave the test helper separate names for the retained
  argument and an overridden target, made a disposable immutable object
  writable for corruption injection, and kept root .git out of the
  generated included-name corpus. Target identities, retained vectors
  and original tests were preserved.
- Focused GREEN passed all 29 tests and 25 generated comparisons.
  A focused follow-up reached two RED failures for explicit policy
  reporting and excluded-path classification. The final refactor
  shares the observation policy constants and recognizes excluded
  target rows as obstructions.
- Final pytest passed **574 tests in 180.45 s, zero failures, errors or skips**,
  including all 545 prior cases and 29 preview cases. All **545 Hypothesis
  examples across 16 properties** passed. The M1b suite retained 76 store and
  50 recovery cases, and M2.1 retained 54 observation and 12 manual Save cases.
  All 30 prior native scratch probes passed independently of pytest.
- Ruff, strict mypy, documentation links and whitespace checks passed.
  Isolated sdist and wheel builds succeeded. The installed-wheel smoke
  test verified a chunked historical State, detected an ordinary edit
  through the public preview, compared exact SQLite file bytes, and ran
  integrity and foreign-key checks. Source and wheel verification used
  only newly created external copies and stores.

The [preview tests](../../../python/tests/test_restore_preview.py) covered
raw-byte order invariance with generated names, exact typed change and
refusal paths, binary data, chunked targets, recursive removals and
conversions. A spawned preview stalled during an ordinary read while a
separate process completed another Space's preview. The first Space then
recorded another Save. The first preview refused Stale after its final
history recheck. The regression suite retains M2.1's three-process Save
and stale-writer cases. Paused-operation interaction with Save is a future
executor obligation because schema v1 has no physical owner.

## N01–N15 independent reference evidence

All 15 reference groups ran on disposable fixture trees. These are
state-specific reference checks, with an independent filesystem reader
and SQL queries. They are not production action or recovery cases. The
fixture uses O = `original\n`, T = `target\n`, U = `external\n` and a
second O/T pair for a partial action. The scratch oracles persist exact
fixture digests, phase, serial and result under their own databases.
They have no production authority. All referenced physical proofs were
read from actual files or inode metadata, and useful payloads have direct
byte or SHA-256 checks in the [reference harness](../../../python/tests/restore_qualification/recovery_probe.py).

| Gate | Independent setup, fault and result | Correct decision and outstanding executor coverage |
| --- | --- | --- |
| N01 | Live O, synced stage T, SQL Prepared/0. Kill a subprocess at the staged barrier. Read original native pair and pins unchanged. | Checked resume or prewrite cancel only. Do not infer an install. Future executor must qualify its actual stage ownership, cancellation and root boundary. |
| N02 | Prepared O/T, SQL Applying/1. Child exchanges f and is killed before progress update. Live T has staged inode, retained O has original inode, SQL still 1. A stale serial updates zero rows. | Verify, sync and record once. Do not swap back. Actual post-action progress replay and durability await executor. |
| N03 | Same Applying state with f and g. Kill after f exchanges. Independent read finds f=T/O and g=O/T in live/retained-or-stage slots, with SQL pins intact. | Classify each action and refuse ordinary Save while owned. Do not rerun f. Executor must prove exact ordered actions and per-Space Save exclusion. |
| N04 | Applying with T installed and O retained. Separate write changes live to U. Evidence records U, O and pinned T. | Pause with intact U and O. Do not replay T. Explicit recovery preservation and pause handling are open. |
| N05 | Applying exchange retains an original open file handle. The old handle writes U while inode, size and restored mtime match O. Actual retained bytes differ. | Preserve T and U and pause. Retained identity alone cannot authorize completion. Full recovery capture awaits executor. |
| N06 | Actual T/O pair then model Materialized/2. A separate reference SQL shared-head predicate changes and rejects the stale commit. Later U survives with O and pins, model Paused/3. | Preserve and make no accepted commit or replay. This includes a SQL model only for the shared-history decision. Production shared acceptance is outside this tranche. |
| N07 | Synced T/O and reference Committed result at original key. Change live to U before inspecting the result. Independent read finds original result T while U and O stay untouched. | Return historical result without refreshing files. Actual lost-ack process and durable completion/release behavior are open. |
| N08 | Two separate reference SQL intents and two process races for an absent name. Each has one NOREPLACE winner and an intact losing stage. | Refuse adoption or replacement by the losing store. Actual multistore owner protocol, crash handling and casefold-positive collision evidence remain open. |
| N09 | Flushed stage and parent, Applying/1. Child installs absent destination and is killed before parent flush and progress. Original stage inode is now the complete visible destination with T. | Revalidate owner, bytes and flush, or pause. Do not republish into its name. Actual locator linkage and power-loss outcome are unqualified. |
| N10 | Publish the recorded inode then move it and put U at the old spelling. Actual original destination appears at its moved spelling with T, foreign replacement holds U, SQL still Applying. | LocationChanged, preserving both. Do not adopt the old spelling or use the marker alone. Relocation control and approved recovery need qualification. |
| N11 | Actual same-device bind alias, symlink/traversal rejection, root rebinding and cross-mount refusal through retained native probes. Live and target reserved names are also tested in preview. | Refuse unsupported scope or pause on substitution. Full nested destination, marker ownership and cross-store protocol remain untested. |
| N12 | Existing empty destination with old open descriptor refuses EEXIST. Both original identity and stage T survive. N09 provides the absent contrast. | Refuse the existing empty target before mutation. Do not exchange or remove it. Full executor and actual command path remain open. |
| N13 | Exchange to T/O, alter benign mtime with exact T, then change exact bytes while retaining that mtime. Actual full bytes distinguish the two states. | Verify exact T under qualified identity rules and pause for mismatch. Do not weaken full bytes or reject purely from benign time drift. Real pre/post policy coverage remains open. |
| N14 | Pending-structure fixture exchanges a file with a directory. Raw non-UTF-8 executable member, 131072 exact bytes, empty directory and opaque symlink survive. Original O inode is retained, with stage metadata and parent synced. Preview separately checks chunked and obstruction cases. | Require exact closure or refuse before mutation. No partial output or discard. Broader obstruction planner and actual chunked executor remain unqualified. |
| N15 | Applying retained O/T pair after exchange, injected directory flush EIO and independent real ENOSPC on bounded private tmpfs. No SQL progress or pin release. | Keep original and installed bytes, report uncertainty. No false Materialized or Completed. Actual Btrfs writeback and every phase/root/flush fault remain open. |

## Scratch schema experiments and remaining gates

The [SQL reference probe](../../../python/tests/restore_qualification/schema_probe.py)
rejected immutable-intent edits, premature pin release, serial skips,
phase jumps and a second active operation in one Space. Another Space
acquired an independent owner. A separate disposable real M1b store
contained two Saves, two completed requests and one incomplete pending
request. An interrupted transactional DDL witness left a v1 raw header
and hot journal, and the existing reader recovered it with every original
v1 row intact. A committed scratch version-2 DDL witness left a v2 raw
header and the existing reader refused before opening as that version.
The independent inspector found unchanged repository, workspace, capture,
request and root rows in both trials.

These two interruption points qualify reference version behavior only.
They leave version changes during spill, crash-safe migration of all
header and marker combinations, a production matching recovery reader
and its admission proof open. The native action contract separately lists
the immutable plan/action/proof fields, original-key ownership, retained
pins and phase machine proposal. Cursor movement requires disentangling
M1b's current version, cursor and sequence invariants. None of these
experiments changed production DDL, schema, format or identity domains.

Historical BASELINE-COPYOUT-20261116 still has the M2.0 reproduced
stale OCaml symlink-buffer finding. Raw-byte symlink proofs here address
an independent native interface. More equivalent application, negative
byte-verification and Dune-environment contrasts are needed for an
approved isolation or separately authorized OCaml correction. No old CI,
production application or physical power-loss readiness is claimed.
[Historical evidence](M2_0_COPYOUT_DIAGNOSIS.md)

The next separately authorized step should close the M2.3 design gates
before any write executor. Review canonical logical and native control
bytes and migration/readers, attachment and active Space ownership,
retention release and exact verification inventory. Then require a
separately authorized executor to pass production N01–N15 and the
historical isolation requirement before restore or copy-out promotion.

## Reproduction and preservation

The controlled fixture root was
`/home/gongahkia/yeokcham-m22-fixtures-NvWxqr` and the run logs,
compiled probe and packages are under `/tmp/yeokcham-m22-xz3loq`.
Run equivalent verification using fresh disposable Btrfs fixture paths
and external scratch directories.

```sh
PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1 \
  HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp" "$TEST_PYTHON" -m pytest \
  python/tests -p no:cacheprovider --basetemp="$BTRFS_FIXTURES/full" \
  --hypothesis-show-statistics --junitxml="$SCRATCH/full.xml"
cc -O2 -Wall -Wextra -Werror -fPIC -shared \
  python/tests/native_qualification/probe_linux.c -o "$SCRATCH/native-probe.so"
python3 -B python/tests/restore_qualification/recovery_probe.py \
  "$SCRATCH/native-probe.so" "$BTRFS_FIXTURES" "$SCRATCH"
PYTHONPATH=python/src python3 -B python/tests/restore_qualification/schema_probe.py "$BTRFS_FIXTURES"
ruff check --no-cache python/src python/tests
ruff format --check --no-cache python/src python/tests
mypy --strict --cache-dir "$SCRATCH/mypy" python/src
python3 -B tools/check_doc_links.py
git diff --check
```

Final HEAD was `9b83ee4dc7f9fe49a2b062c3586f0e960a88ea0c`. The initial 574 paths
retained their modes. Hashes matched on all 571 outside the three scoped
store/object/observation edits. Six new paths complete the tranche, the
preview module, its test module, two standalone reference scripts and
two documents. No Git mutation was made, and the index remained clean.
