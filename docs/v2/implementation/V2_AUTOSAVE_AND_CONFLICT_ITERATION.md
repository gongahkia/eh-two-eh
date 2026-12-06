# Automatic Save and conflict workflow iteration

This iteration tests two promises from the V2 product goal. An edit can
remain private in an exact Save. A reviewer can choose what becomes shared
while their own working files stay available. [V2 acceptance criteria](../V2_DEFINITION_OF_DONE.md)

## Automatic Save feedback

The human `status` report separates the last automatic check from the
current login-service state. The observation records its wall time and the
private Save it matched, including when that Save came from a manual
command. The timestamp describes the check. The current service state is
shown when systemd identifies the repository's installed unit.

A disposable runtime-linked systemd user unit verified an editor-style
atomic replacement, an active supervisor blocked by an unsupported FIFO,
a stopped supervisor with an unsaved rename, and restart catching up to
exactly Save #2. All unit changes were scoped to the temporary user runtime.
[Renderer and status tests](../../../python/tests/test_terminal_output.py) ·
[Unit lookup tests](../../../python/tests/test_cli_autosaves.py)

## Save verification performance

The existing 10,000-file, 104,857,600-byte fixture ran from two archived
Git trees. The baseline was `9712c6131de78c3333c876e3a356912bdddab7a7`.
The candidate was `a4a5d95ff0c434b4319e31bab48d929af8ed0de1` with tree
`b8839abcc5b14f82d64be2530d43a2bd5116b434`. Both passed the five-second
nearest-rank p95 gate on this host and independently matched all twelve
expected State IDs. The earlier misses record separate runs under
different host conditions. A smaller end-to-end result in one pair is
evidence for this pair. The paired CPU test below isolates the traversal
change. [Previous qualification](V2_TEAM_BOOTSTRAP_QUALIFICATION.md#automatic-save-latency)

| Run | Median elapsed | p95 elapsed |
| --- | ---: | ---: |
| Baseline | 3.01 s | 3.27 s |
| Verification-only traversal | 2.85 s | 3.01 s |

A separate CPU test constructed one canonical fixture in memory, then
alternated call order for sixteen pairs of full snapshot traversal and
verification-only traversal. Median CPU time was 0.385 s with
entries and 0.362 s with no per-path entries, about 5.9%
less CPU for one traversal. The new path still checks the entire closure
and source, path, entry and object budgets. Missing objects and resource
limits are covered by the verifier test.
[Verifier test](../../../python/tests/test_core.py)

Both end-to-end runs used CPython 3.14.8 and admitted SQLite 3.54.0 on
Linux x86-64 `7.2.15-4-omarchy`, Intel Core i7-1355U, and local Btrfs
`rw,noatime,compress=zstd:3,ssd,discard=async,space_cache=v2` under
`/home`. Run from each extracted tree with an existing scratch
directory on that mount.

```sh
PYTHONPATH="$PWD/python/src" python3.14 -B \
  python/tests/native_qualification/managed_save_latency.py "$BTRFS_SCRATCH" --setup-timeout 600
```

```csv
save,baseline_seconds,verify_only_seconds,verified_state
1,3.2351572740003576,2.800560138000037,05e11ad20f69a66563c91b03736debfc097bdbb97e02c8025979d676859ea401
2,2.935102939999979,2.8220125120001285,b2ccca654619415694b8516d454566d443a6734f72c38308749bf46df5486e63
3,2.8272821430000477,2.9458139919997848,ee1aaca343f342794d9731d0834c7642bc5510e99d7f5fb005985b31c6e4452b
4,2.9821025920000466,2.9826496519999637,c43eaca8e40a05fdb4508244e8c9c264311d3ea40c03adb1a52962d8921fd8c6
5,3.071315085000151,2.7982883669997136,ddf3edc56d4a72971b1b0d63a7a7ed76fb9371fd053a83d2ca47085a6792907e
6,3.016276929000014,2.894839172999582,8e932b4ae785f099a27047adbf8655be3e39e5b82db8fa35ef559070d856d5d9
7,2.8744605840001896,2.8225741989999733,dff6f5e8f7a4cc483c311d0e9840c88aab1fa9b0e8110e4493a9ff82de77f4f9
8,2.910583896999924,2.7603963950000434,7f3ccd3b0c25287d39660af0c9aa36f8bb4333185980f093766c9e8e139b3edd
9,3.191024423000272,2.9037387230000604,b4d6f68ab49bfbcab7cb15c2ec5d06f231c5e07a515979cc568ff0a0a44fbfd8
10,2.999786494000091,2.764248881000185,9dcbf1e41751cfee2d09feeca5425efd668ae923e301c271b23245c6417d5c10
11,3.269953522999913,2.8803815960000065,4e840b84a5f4293777896a4b5c8994870a5a10f9b432743a39a36a7a1f269237
12,3.085766130000138,3.0074926289998984,3c78c86e540a10931c1bfdee9374c8316cc2ddf8efc93b29765c5b75e8e917e7
```

## Reference-host rerun after reviewer catch-up

The benchmark above ran on `45dc75a` using Linux 7.2.15-4-omarchy
x86-64, an Intel Core i7-1355U, CPython 3.14.8, and admitted SQLite
3.54.0. The local Btrfs mount used `rw,noatime,compress=zstd:3,ssd,
discard=async,space_cache=v2`. The native suite ran after the benchmark.

The fixture of 10,000 files and 104,857,600 bytes passed the 5.0-second
target with a 3.084320767000463-second p95 and a 2.8556458735001797-second
median. Each Save matched the independently computed State and the
corresponding `verified_state` in the earlier table. This is one rerun
under the reference profile.

```csv
save,seconds
1,3.084320767000463
2,2.8789294119997066
3,2.841663802999392
4,2.8696279440009675
5,2.8892003020009724
6,2.929678717999195
7,2.7748871499989036
8,2.8144785950007645
9,2.809188193999944
10,2.882164152999394
11,2.7347199899995758
12,2.7638698359987757
```


## Durable Save verification and isolated edit latency

The unchanged native suite on `37e1029` passed 1,449 tests and six
subtests before the change. The final code at `d2b4c6b` passed the unchanged
maximum-size reference fixture. On Linux x86-64 7.2.15-4-omarchy, the fixture
used CPython 3.14.8, SQLite 3.54.0 and local Btrfs with `noatime`.
It waited for Ready, wrote one file per edit and independently computed
the expected snapshot for each of twelve durable receipts.

The baseline phase timers identified two native observation passes and
object publication as the largest costs. Median publication was 1.30
seconds, including 0.74 seconds for durable closure verification.
Native Saves now sync reused objects without first reading their payload
from the Store and spool. They verify the entire closure from the durable
Store after object and directory sync, before advancing the Save cursor.
Read-only observation still verifies its detached export. Both filesystem
scans and the binding recheck remain in place. A fault test corrupts a
reused frame after directory sync, checks that no new Save commits, then
repairs the fixture and verifies the exact retry.
[Managed capture regressions](../../../python/tests/test_managed_capture.py)

An isolated change hint waits 250 ms. Later hints in the same burst use
the existing 500 ms quiet window and five-second bound. The latency
fixture includes this delay.

| Run | Median elapsed | Nearest-rank p95 | Five-second target |
| --- | ---: | ---: | --- |
| Unchanged baseline with phase timers and two compiler jobs | 4.160 s | 5.538 s | Missed |
| Read elimination with two compiler jobs | 4.189 s | 5.699 s | Missed |
| Durable closure verification with two compiler jobs | 4.010 s | 5.126 s | Missed |
| Final code with two compiler jobs | 4.113 s | 7.034 s | Missed |
| Final code, reference workload | 3.300 s | 4.237 s | Passed |

The compiler runs added two GCC 16.2.1 `-O2` compilation processes
outside the project. Other host activity varied, so those sequential
samples do not isolate the speedup. The final loaded run missed the
target in its two slowest edits. The reference run used the same
repository and file limits without the added compilers.

```csv
save,reference_seconds,expected_and_verified_state
1,2.498544459,05e11ad20f69a66563c91b03736debfc097bdbb97e02c8025979d676859ea401
2,2.926079877,b2ccca654619415694b8516d454566d443a6734f72c38308749bf46df5486e63
3,4.146615364,ee1aaca343f342794d9731d0834c7642bc5510e99d7f5fb005985b31c6e4452b
4,3.398170059,c43eaca8e40a05fdb4508244e8c9c264311d3ea40c03adb1a52962d8921fd8c6
5,3.269530602,ddf3edc56d4a72971b1b0d63a7a7ed76fb9371fd053a83d2ca47085a6792907e
6,3.008279463,8e932b4ae785f099a27047adbf8655be3e39e5b82db8fa35ef559070d856d5d9
7,2.957020086,dff6f5e8f7a4cc483c311d0e9840c88aab1fa9b0e8110e4493a9ff82de77f4f9
8,3.683938645,7f3ccd3b0c25287d39660af0c9aa36f8bb4333185980f093766c9e8e139b3edd
9,3.330536106,b4d6f68ab49bfbcab7cb15c2ec5d06f231c5e07a515979cc568ff0a0a44fbfd8
10,4.236833769,9dcbf1e41751cfee2d09feeca5425efd668ae923e301c271b23245c6417d5c10
11,3.386494929,4e840b84a5f4293777896a4b5c8994870a5a10f9b432743a39a36a7a1f269237
12,2.720855647,3c78c86e540a10931c1bfdee9374c8316cc2ddf8efc93b29765c5b75e8e917e7
```

A fresh agent used the public guide to start the foreground watcher,
record two private edits across a watcher restart, and inspect both
exact diffs. An ignored-file-only edit produced no new Save. The
agent needed a canonical absolute state path and noticed that normal
Ctrl-C shutdown printed a worker traceback.

The post-change native run passed 1,450 tests and six subtests before
reporting a pytest worker crash on the governed evolved-revision case.
That case, its plain-profile variant and both new regression checks
passed in a separate non-parallel rerun. The cause of the worker exit
was unverified. Lint, formatting, strict type and documentation link
checks passed.

### Reference and simultaneous Save checks

The follow-up used the same x86-64 Btrfs `noatime` profile with CPython
3.14.8, SQLite 3.54.0 and an Intel Core i7-1355U. The watcher uses typed
Linux calls for native opens and bounded positional reads for Store
frames. Both native passes, the binding recheck and complete durable
closure verification still run. In six microbenchmark samples per
revision, each measuring 80,000 warm reads of a 10,489-byte frame, median
process CPU time for that loop was 0.427 s before the change and 0.167 s
after it. The run order was before, after, after, before.

The reference uses 12 successive edits in one Space. The added load trial
uses two Spaces in the same Store, each with 10,000 files totaling 100 MiB.
It writes one edit in each Space before waiting for the pair of durable
receipts. Both Space IDs and all 24 States must match the fixture before
reporting latency. The two compiler jobs run outside the workspaces.

| Run | Receipts | Median | p95 |
| --- | ---: | ---: | ---: |
| Previous code, simultaneous edits with compilers, first run | 24 | 6.679 s | 8.078 s |
| Updated code, simultaneous edits with compilers | 24 | 3.632 s | 4.241 s |
| Previous code, simultaneous edits with compilers, repeat | 24 | 3.348 s | 4.285 s |
| Updated code, single-Space reference | 12 | 1.990 s | 2.007 s |

The first baseline overlapped automated pilot seeding and some focused
tests. The compiler setup stayed the same for the repeat. The repeat
confirms that the earlier baseline overstates the gain attributable to
the code. Sustained build load across machines remains unqualified.

Run the [native latency fixture](../../../python/tests/native_qualification/managed_save_latency.py)
with an existing private scratch directory under `/home`. Add `--spaces 2`
for simultaneous edits. The process emits JSON lines with per-Save timing,
the verified State and, in the two-Space run, the Space ID.

The full native suite with Git and Jujutsu 0.46.0 on the path passed all
1,451 tests. Its seven warnings were CPython deprecation warnings from
fork-based interruption fixtures. Ruff, strict mypy, documentation links,
workflow checks, and the wheel build also passed.


### Reuse verified file content in Automatic Saves

The watcher keeps a bounded, process-local cache for the checked Save and
attachment. It reads and hashes working file bytes before reusing a content
identity. It still makes both native passes, checks the binding, syncs objects
and verifies the complete retained State before committing. Cached frames count
toward the same observation budget. If a reused frame is missing, the watcher
can rebuild it by observing the exact frozen State under the original pending
request. An intervening edit leaves that request pending and keeps the last
completed Save. Native regressions exercise same-size edits with a restored
mtime, an executable-bit change, missing chunk repair and the intervening edit.
[Managed capture regressions](../../../python/tests/test_managed_capture.py)

The 10,000-file, 100 MiB fixture ran on Intel Core i7-1355U performance
cores 0 and 2 with Linux x86-64 `7.3.6-11-omarchy`, CPython 3.14.8, SQLite
3.54.0 and local `/home` Btrfs `rw,noatime,compress=zstd:1,ssd,discard=async,space_cache=v2`.
Each run checked 12 durable States with the independent fixture oracle.
The optional `--phases` probe collects supervisor and worker timestamps
and aggregate I/O counts around the normal CLI and worker paths.
Uninstrumented passes provide the reference measurements for the five-second target.
[Latency fixture](../../../python/tests/native_qualification/managed_save_latency.py)

The reference series used baseline, candidate, candidate, baseline order.
The p95 is the slowest of 12 samples in each run.

| Run order | Median | p95 |
| --- | ---: | ---: |
| Baseline `9b78125` | 4.130 s | 4.636 s |
| Candidate `16f0822` | 3.678 s | 4.019 s |
| Candidate repeat | 3.903 s | 4.631 s |
| Baseline repeat | 3.901 s | 4.342 s |

The profiled reference runs had p95s of 4.554 s (baseline) and 6.075 s
(candidate). For separate load runs, two identical GCC 16.2.1 `-O2` rebuild
loops started after the watcher reported Ready, one per pinned core. The
loaded baseline measured 5.827 s median and 8.174 s p95. The loaded candidate
measured 4.383 s median and 6.336 s p95. Both loaded runs exceeded five seconds.
The first loaded candidate launch stopped during cold initialization and
recorded no timed edits. The completed repeat used the same compiler workload.

For the one-file edits, exact reconstruction of the baseline fixture accounts
for 10,002 spooled frames and 105,917,755 bytes per Save. The phase probe
observed three frames and 450,703 spooled bytes on the warm candidate. Median
first-scan time was 1.51 seconds on the profiled baseline and 1.04 seconds on
the profiled candidate. The profiled candidate still had a 6.08-second tail
sample. That Save spent 2.17 seconds verifying the retained closure and 1.26
seconds in the second scan. The 10,002 present-object sync calls took a median
0.12 seconds. That phase accounted for little of the tail, and the optimized
path uses the existing sync and durability checks.

All 96 durable receipts matched the same 12 independently calculated States.
The raw elapsed times include debounce.

```csv
save,baseline_1_s,candidate_1_s,candidate_2_s,baseline_2_s,profiled_baseline_s,profiled_candidate_s,loaded_baseline_s,loaded_candidate_s,verified_state
1,4.113074473,4.018754834,3.521868504,4.136839615,4.060791569,4.027385241,8.174213258,6.335808146,05e11ad20f69a66563c91b03736debfc097bdbb97e02c8025979d676859ea401
2,4.130385827,3.680449858,3.723629429,3.870138600,4.167582741,4.338685082,6.708944816,4.710386003,b2ccca654619415694b8516d454566d443a6734f72c38308749bf46df5486e63
3,4.016286331,3.745319890,3.593258772,4.165792260,4.278043811,4.122826428,6.795950021,4.275950852,ee1aaca343f342794d9731d0834c7642bc5510e99d7f5fb005985b31c6e4452b
4,4.130459168,3.261955761,4.453366575,3.858929782,4.057768925,4.087487668,5.958104104,4.467861430,c43eaca8e40a05fdb4508244e8c9c264311d3ea40c03adb1a52962d8921fd8c6
5,4.636306050,3.535637439,4.579828856,3.915486013,4.263707048,4.155771181,5.902635984,4.318620497,ddf3edc56d4a72971b1b0d63a7a7ed76fb9371fd053a83d2ca47085a6792907e
6,4.456311321,3.808007804,4.630660325,3.881324233,4.554052464,4.473947302,5.370909337,4.230655157,8e932b4ae785f099a27047adbf8655be3e39e5b82db8fa35ef559070d856d5d9
7,4.511400690,4.005831937,3.942579470,3.864552265,4.182321101,6.075227680,5.752174685,3.983983078,dff6f5e8f7a4cc483c311d0e9840c88aab1fa9b0e8110e4493a9ff82de77f4f9
8,4.486216790,3.636238234,3.402835882,3.883035439,3.855792547,4.822491399,6.176866149,5.683860833,7f3ccd3b0c25287d39660af0c9aa36f8bb4333185980f093766c9e8e139b3edd
9,4.023128208,3.896960086,3.576593877,4.254532274,4.178173982,5.103097776,5.740946938,4.933010789,b4d6f68ab49bfbcab7cb15c2ec5d06f231c5e07a515979cc568ff0a0a44fbfd8
10,3.863853245,3.676373900,3.864132447,3.886817976,3.976342248,4.420861787,5.619639144,4.377118268,9dcbf1e41751cfee2d09feeca5425efd668ae923e301c271b23245c6417d5c10
11,3.854375530,3.516271266,4.358928552,4.282852520,4.331539442,3.628320568,5.063357027,4.389370839,4e840b84a5f4293777896a4b5c8994870a5a10f9b432743a39a36a7a1f269237
12,4.213772414,3.272417443,4.229227054,4.341680770,4.411401021,3.554800657,5.244120017,4.202053993,3c78c86e540a10931c1bfdee9374c8316cc2ddf8efc93b29765c5b75e8e917e7
```

A fresh user initialized a dispatch workspace and used the foreground
watcher to capture the Dock 7 edit. A generated-file-only edit created no
additional Save. After a clean stop, the first automatic check on restart
captured the offline Dock 9 edit. The route map retained the same SHA-256.
A second user attached that exact Save in another Space. A FIFO blocked
capture and left the earlier State durable. Removing the FIFO let the same
watcher capture Dock 11. Both Saves verified, the route map still matched,
and the original checkout and its unsaved private reminder kept their bytes.

The affected native suite passed 197 tests across observation, managed Saves,
checkout, restore, backup and peer workflows. All 375 portable tests passed,
along with Ruff, strict mypy, documentation and workflow checks. A clean Linux
guest installed the wheel offline and verified the contents of an Automatic
Save with `history-verify` and `diff 0 1`.

## Conflict and acceptance trials

Fresh low-reasoning agents used the quickstart, CLI workflow guide and
human terminal output at 80 columns. Each exercised independent Stores
on the same machine. Reviewers worked from a verified checkout with two
signed proposals editing the same line.

- In the first task, the combined preview named the conflict in
  `schedule.txt`. The reviewer found the single-revision preview commands
  in the guide, chose the Friday delivery, and verified the accepted
  checkout. The reviewer’s original schedule and unsaved note survived.
- The second task used the revised conflict prompt. A combined attempt to
  write an acceptance intent returned exit 1 and produced no intent file.
  The reviewer followed the prompt, chose Monday, and checked the new
  checkout. Both calls with the same acceptance key returned the same
  record. The private note and original working schedule again survived.
- The repeated response initially looked like a new acceptance. The third
  agent used the same existing intent and key twice after the receipt
  wording change. Each response identified a replay, reported the same
  accepted record, and left both working files byte-for-byte equal.
  Replay is determined at the existing store transaction boundary.

The simulated reviewers used a preinstalled CLI and disposable identities.
The acceptance criteria still call for an independent human newcomer.
[Conflict guidance](../CLI_WORKFLOWS.md#review-and-accept-shared-work)

## Regression checks

The full suite on the conflict-guidance commit `0e7d399` passed 1,438
tests and six subtests, with zero failures and skips and five fork-related
test warnings. The acceptance receipt change then passed 12 focused tests
covering CLI collaboration, signed replay and evolved selections. Six
collaboration and history tests, including composition and reconciliation,
also passed during the preliminary replay check. Ruff, strict mypy,
documentation links, both workflow shell checks, and the source and wheel
build passed.

The implementation commits cover status freshness (`57caff3`), closure
verification (`a4a5d95`), conflict guidance (`0e7d399`) and acceptance
replay wording (`0a51a5e`).

## Follow-up blind team workflow

Four independent low-reasoning agents used the quickstart, workflow guide
and human CLI on the same Linux/Btrfs host. The first installed the offline
wheel of `2659795`, initialized a populated private project and issued a
separate trust reference for its empty shared history. Two agents cloned
that repository into separate Stores, then worked concurrently on release
notes and a setup checklist. They used the same authorized publisher key.
Each published one finished file from a private Save and retained a draft.

The reviewer received both offers, previewed and approved the combined
selection, and accepted it once. An independent verification clone
contained exactly the two finished files, byte-for-byte equal to the
original submissions. The three private drafts and the operator's initial
planning file stayed in their respective workspaces. All five Spaces
shared one repository identity. The handoffs used local files on the same
host.

The reviewer successfully inferred the repeated `--select` syntax. One
contributor expected its revision offer to be a directory. The guide now
shows how to approve multiple revisions and distinguishes the invitation
directory from the single revision file. The reviewer's first verification
clone refused an invitation containing a carriage return introduced by
the trial's terminal wrapper. The unwrapped CLI emitted the identical
reference with LF line endings. [Sharing and review guide](../CLI_WORKFLOWS.md#share-paths-from-a-save)
