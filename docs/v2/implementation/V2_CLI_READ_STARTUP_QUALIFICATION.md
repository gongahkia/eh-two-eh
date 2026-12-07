# Fresh CLI startup for contextual reads

On the qualified fixture, `status --recorded --json` median elapsed time
fell 35% for one file and 36% for 10,000 files in the original fresh-process
trial. The later [snapshot reuse measurements](#snapshot-reuse) report
warm reads separately.
[Foreground latency target](../D2_PYTHON_ARCHITECTURE_RFC.md#17-nonfunctional-goals-and-fair-evaluation)

Contextual `status`, `history`, `history-verify`, `space-list` and `diff`
construct their own command parsers using the existing argument definitions.
Top-level help and explicit Store commands use the full parser. Recorded
JSON status avoids loading the archive and private exchange adapters, reference
transfer client, managed capture supervisor and terminal patch renderer.
Human status still reads the installed login service state when applicable.

The four copy-out Recovery pause tables are created with their final names.
This avoids scanning and rewriting the inherited SQLite catalog four times
while building the in-memory catalog used for admission. Qualified SQLite
produced byte-for-byte equal ordered `(type, name, tbl_name, sql)` rows for
all 12 affected catalogs, including the governed portable archive catalog.
Store admission still compares all expected catalog rows and checks metadata
integrity, repository identity, the qualified runtime and native attachment
binding. [Catalog construction](../../../python/src/yeokcham/copy_out_recovery_schema.py)
· [CLI argument definitions](../../../python/src/yeokcham/cli.py)

## Paired measurements

The baseline was `624a48b`. The candidate added only `3d6478f` and `4b77447`.
The test host used an Intel Core i7-1355U, Linux 7.3.6-11-omarchy, local Btrfs
with `noatime`, CPython 3.14.8 and SQLite 3.54.0. The one-file benchmark was
pinned to CPU 4 and the 10,000-file, nearly 100 MiB benchmark to CPU 5. The
large project used one exact Save, checked against an independent State
calculation. Each invocation was a fresh Python process with cached package
bytecode on a warmed fixture. One untimed pair preceded the timed pairs for
each command. The order of baseline and candidate alternated each pair. Other
desktop work continued. The recorded trials started with a one-minute load
average of 5.3 and ended at 11.6. Later trials reached 17.4.

| Fixture | Command | Pairs | Baseline median elapsed / CPU | Candidate median elapsed / CPU | Recorded elapsed p95, baseline → candidate |
| --- | --- | ---: | ---: | ---: | ---: |
| One file | `status --recorded` | 20 | 2.665 / 2.598 s | 1.739 / 1.699 s | 3.003 → 2.001 s |
| 10,000 files | `status --recorded` | 20 | 2.775 / 2.654 s | 1.780 / 1.721 s | 3.112 → 2.432 s |
| One file | `history --limit 50` | 10 | 2.914 / 2.660 s | 1.810 / 1.753 s | |
| 10,000 files | `history --limit 50` | 10 | 3.056 / 2.692 s | 1.903 / 1.782 s | |
| One file | Live `status` | 6 | 2.864 / 2.782 s | 1.953 / 1.871 s | |
| 10,000 files | Live `status` | 6 | 8.668 / 7.814 s | 7.791 / 6.847 s | |

Each pair returned byte-identical JSON. Recorded status reported the exact
current Save with `working_check: recorded` and `working_state: unknown`.
Live status reported `working_check: live` and `working_state: clean` after
scanning working files. The history workload returned one retained Save
from a page with a 50-row limit. Recorded p95 uses the nearest-rank statistic
over each set of 20 samples. A quiet-host p95 remains unverified.

## Profile

The first cProfile run on the qualified baseline attributed 1.745 s to
importing the CLI, 307 ms to expected-catalog construction and 96 ms to
constructing the full parser. In the paired one-file recorded profiles
collected after implementation, the following elapsed spans were measured.
The profiled spans include nested work and instrumentation overhead.

| Phase | Baseline | Candidate |
| --- | ---: | ---: |
| CLI imports | 2,384 ms | 1,178 ms |
| Parser build | 158 ms | 30 ms |
| Store admission | 392 ms | 115 ms |
| Expected catalog construction within admission | 363 ms | 90 ms |
| Native runtime qualification | 9 ms | 7 ms |
| Status read | 120 ms | 106 ms |

Each profile performed one native runtime qualification, one Store admission
and five metadata image profile checks. Recorded status skipped live
observation. Separate `-X importtime` runs counted 169 project imports on the
baseline and 148 on the candidate. The remaining imports include the Store
reader and its profile dependencies.

## Reproduction

Set `QUALIFIED_PYTHON` to the qualified launcher, `SCRATCH` to a disposable
Btrfs directory below `/home`, and `BASELINE` and `CANDIDATE` to their respective
`python/src` directories. Give each run a distinct profile directory if using
`--profiles`. To reproduce the 20 warm recorded pairs with the fixture, discard
the first pair from the 21 samples. Select `--operation history` or
`--operation status` to time the separate workloads.

```sh
q=python/tests/native_qualification/foreground_inspection.py
taskset -c 4 "$QUALIFIED_PYTHON" "$q" "$SCRATCH" \
  --baseline "$BASELINE" --candidate "$CANDIDATE" \
  --files 1 --repetitions 21 --operation recorded
taskset -c 5 "$QUALIFIED_PYTHON" "$q" "$SCRATCH" \
  --baseline "$BASELINE" --candidate "$CANDIDATE" \
  --files 10000 --repetitions 21 --operation recorded
```

[Foreground fixture](../../../python/tests/native_qualification/foreground_inspection.py)

The qualified parser parity and contextual CLI suites passed all 23 tests.
The generated console entry point matched the baseline JSON and human
recorded-status output and both top-level help variants. Ruff, strict mypy
and documentation link checks passed. The command-selective fixture was
smoke-tested on one file for recorded status and history.

## Snapshot reuse

Status reads the private Save, restore ownership, managed activity, rebound
attachment and accepted records from the same metadata image. A bounded
history page reads its cursor and reference from the image supplying the
page. Store admission checks the profile and contextual discovery verifies
attachment ownership.
Live status and diff observe working files independently and check a fresh
metadata image for the Save, restore ownership and binding after observation.
A regression test commits another Save during observation and confirms that
status leaves working files unchecked with a stale-inspection reason.
[Inspection implementation](../../../python/src/yeokcham/local_inspection.py)
· [Contextual regression](../../../python/tests/test_contextual_cli.py)

On Linux 7.3.6-11-omarchy, Btrfs with `noatime`, CPython 3.14.8, and
SQLite 3.54.0, the baseline was `67ca393` and the candidate added the
inspection changes in `58cbbc3`. Each warm workload ran 30 calls to
`cli.main` after one untimed call in each version's pre-imported process
on CPU 7. The timings include the parser, attachment discovery, Store
admission and JSON rendering to memory. Both fixture sizes had one Save.
The warm results matched across versions.

| Fixture | Warm command | Baseline median / p95 | Candidate median / p95 |
| --- | --- | ---: | ---: |
| One file | `status --recorded` | 56.22 / 59.19 ms | 40.58 / 42.63 ms |
| 10,000 files | `status --recorded` | 62.40 / 64.74 ms | 44.67 / 49.39 ms |
| One file | `history --limit 50` | 61.27 / 64.96 ms | 33.78 / 35.12 ms |
| 10,000 files | `history --limit 50` | 65.76 / 68.49 ms | 36.18 / 38.53 ms |

Both versions met the warm targets for these fixtures. On the one-file
fixture, the recorded status profile opened five metadata images on the
baseline and three on the candidate. History went from six to three, live
status from nine to four, and working diff from seven to four.

The fresh CLI pairs used CPU 5, warmed bytecode and alternating version
order. Each workload discarded its first pair and retained 20 pairs.
Every sample matched the expected Save and, where relevant, the live
working State. Recorded status and history also returned byte-identical
JSON in separate parity checks for both sizes.

| Fixture | Fresh command | Baseline median / p95 | Candidate median / p95 |
| --- | --- | ---: | ---: |
| One file | `status --recorded` | 0.690 / 0.704 s | 0.663 / 0.698 s |
| 10,000 files | `status --recorded` | 0.629 / 0.691 s | 0.610 / 0.646 s |
| One file | `history --limit 50` | 0.800 / 0.841 s | 0.766 / 0.799 s |
| 10,000 files | `history --limit 50` | 0.619 / 0.646 s | 0.600 / 0.624 s |
| One file | Live `status` | 0.760 / 0.884 s | 0.715 / 0.849 s |
| One file | Working `diff`, edited | 0.722 / 0.774 s | 0.681 / 0.750 s |

The p95 values use the nearest-rank statistic for each workload. Fresh
command time includes Python and CLI startup. Live command time also
includes scanning working files. These runs used the shared workstation
while other work continued. The one-minute load average was 4.56 at the
start, 5.65 after the one-file runs, and 3.93 at the end.

The qualified contextual, restoration inspection, parser and attachment
suites passed. The separate concurrent-Save test passed, as did the peer
history checks, strict mypy, Ruff and documentation link checks.
