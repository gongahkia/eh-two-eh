# Foreground inspection and shared-Store Save qualification

Tests used an Intel Core i7-1355U, Linux 7.3.6-11-omarchy, local Btrfs
`noatime`, CPython 3.14.8 and SQLite 3.54.0. The baseline was `8eca9dc`.
The comparison applied only the foreground and scheduler changes from
`7d4668e` and `bdd3d53` to that baseline. Synthetic loads and the workloads
below used explicit CPU affinity. Other desktop work continued during the
measurements, so elapsed time varied even with a fixed CPU mask.

## Foreground inspection

Contextual `status` and ordinary `diff` now read through the Store reader
already admitted during workspace discovery. Each metadata read still checks
its binding. Observation compares the fresh native stat fields directly with
the already admitted stamp when the scanner only needs a comparison. A
mismatch still checks for a foreign device or protected directory before
reporting an unstable attachment. Both observation passes and native binding
checks remain in use. Seeded attachment also benefits from the comparison
change because it uses the same scanner to check installed bytes. The
attachment publication, sync and activation sequence remains in use.

The fixture reuses a single exact Save and alternates baseline and candidate
on CPU 4. It precompiles the package sources and launches a fresh CLI process
per sample. One status deliberately skips observing working files, the live
status and clean diff compare a clean checkout, and an edited diff changes
one text file without performing a Save. Each attach uses an absent
destination and checks the State and all file bytes and executable bits.
The 256-file fixture has about 2.55 MiB. The 10,000-file fixture has just
under 100 MiB.

| Files | Command | Baseline median elapsed / CPU | Candidate median elapsed / CPU | Baseline elapsed samples | Candidate elapsed samples |
| ---: | --- | ---: | ---: | --- | --- |
| 256 | `status --recorded` | 3.065 / 2.739 s | 2.992 / 2.742 s | 2.660, 3.135, 3.065 s | 2.834, 2.992, 3.032 s |
| 256 | Live `status` | 4.080 / 3.105 s | 4.051 / 3.146 s | 4.080, 3.431, 4.107 s | 4.051, 3.902, 4.698 s |
| 256 | Clean working `diff` | 3.329 / 3.083 s | 4.064 / 3.107 s | 3.329, 3.593, 3.154 s | 4.523, 4.064, 3.352 s |
| 256 | Edited working `diff` | 3.468 / 3.078 s | 3.372 / 3.065 s | 3.291, 3.861, 3.468 s | 3.372, 4.132, 3.141 s |
| 256 | `attach` | 6.929 / 4.786 s | 5.846 / 4.408 s | 6.849, 6.929, 7.254 s | 6.397, 5.846, 5.789 s |
| 10,000 | `status --recorded` | 2.732 / 2.637 s | 2.671 / 2.591 s | 2.876, 2.588 s | 2.790, 2.551 s |
| 10,000 | Live `status` | 8.248 / 8.023 s | 8.321 / 7.814 s | 8.305, 8.191 s | 8.845, 7.796 s |
| 10,000 | Clean working `diff` | 10.016 / 9.881 s | 9.518 / 9.385 s | 10.111, 9.921 s | 9.609, 9.428 s |
| 10,000 | Edited working `diff` | 10.562 / 10.419 s | 10.168 / 10.034 s | 10.605, 10.518 s | 10.196, 10.141 s |
| 10,000 | `attach` | 80.665 / 52.927 s | 73.530 / 49.389 s | 82.866, 78.463 s | 74.058, 73.002 s |

Separate cProfile runs on the 256-file fixture counted two Store admissions
for baseline status and ordinary diff and one for the candidate. Live status
calls constructing native stamps fell from 2,698 to 648. The attach made five
seeded-image verifications and three complete retained State verifications
in each version. Stamp constructions fell from 13,601 to 3,351, and the five
seeded-image verifications accounted for 1.300 s of cumulative wall time in
the baseline profile and 1.204 s in the candidate profile. The profiles
include instrumentation overhead. Attachment took less wall and CPU time
in both fixture sizes. Both 10,000-file diff variants had lower elapsed
and CPU medians.
Clean diff elapsed time increased on the 256-file fixture while process
CPU stayed close. Live status wall times were similar. All 50 timed
samples reported their expected State. The sample counts are too small
for a tail-latency claim.

### Recorded status budget

The candidate profile attributed 2.678 s to importing the CLI, 0.375 s
to Store admission and 0.139 s to reading status. Constructing the expected
SQLite schema accounted for 0.344 s inside Store admission. Separately,
Linux, SQLite build and mount admission took 7.3 ms, down from 14.2 ms
with the duplicated open. Argument parsing took 0.111 s. These profiled
spans include nested work. No service ran during the foreground measurements,
so the slow recorded reads had no worker queue wait.

A lower-load, one-file diagnostic on CPU 5 used seven fresh CLI processes
with cached bytecode and no added compiler jobs. Every invocation reported
the same Save and left working files unchecked. Elapsed samples were
2.712, 2.940, 2.866, 2.969, 2.684, 2.658 and 2.569 s. In a separate
instrumented process, CLI imports took 1.665 s. The first recorded status
took 466 ms after imports, including 319 ms of Store admission. Six
subsequent calls in that process took 166–201 ms, with 21–35 ms of Store
admission, 5 ms of runtime checks and 71–90 ms of status reads. Reusing
the Python process is diagnostic and is outside ordinary CLI invocation.
The host load average was 6.98 and CPU 5 was 43% idle in the preceding
two-second interval. The warm metadata target of p95 at or below 100 ms
was missed in this sample. A quiet-host p95 remains unverified.
[Original foreground target](../D2_PYTHON_ARCHITECTURE_RFC.md#17-nonfunctional-goals-and-fair-evaluation)
· [Fresh CLI startup follow-up](V2_CLI_READ_STARTUP_QUALIFICATION.md)

An early 10,000-file baseline reached live status and both diff variants but
the probe compared complete Unix modes after attach. Attach intentionally
restores the recorded executable distinction and applies private file
permissions, so the fixture now checks the supported bit and regular-file
type. The first paired large run also exceeded its 240-second initialization
deadline during heavy machine load and recorded no timed samples. The rerun
gave setup 600 seconds.

[Foreground fixture](../../../python/tests/native_qualification/foreground_inspection.py)

## Three active Spaces in one Store

Two of the Spaces each had a 10,000-file, nearly 100 MiB checkout and the
third held one text file. Each round waited for both large Save workers to
start, then wrote the small edit. Two separate GCC 16.2.1 `-O2` compiler
process loops ran on CPUs 6 and 7 while the supervisor and workers shared
CPUs 5, 6 and 7. The timer ran from completion of the write through the
supervisor's durable checked receipt. The first startup pass independently
checked all three intended States before reporting Ready. After the timed
rounds, history verification reopened the Store from each Space.

The stock scheduler had both worker slots occupied and submitted the small
job 9.19–14.38 s after the native hint. Small-job metadata lock admission took
at most 1.78 ms and publication lock admission at most 0.29 ms in those
baseline rounds. These spans include the ordinary lock-admission work as
well as waiting for the lock. Worker timestamps located the main delay
before dispatch, with the small worker starting after the first large job
completed in every baseline round.

The scheduler now has one additional slot available to a due, hinted Space
whose last successful observation contained at most 128 entries and 1 MiB
of leaf data, while neither job in the two regular slots has a similarly
small prior observation. The last footprint can differ from the work
required by the next scan. The worker still performs full observation,
publication, retained closure verification and durable receipt processing
with the existing locks. First observations and `--once` continue to
dispatch through the two regular slots.

The candidate submitted the due small edit 0.301–0.303 s after the hint.
Its first extra process took 3.03 s from dispatch to worker entry. The later
dispatches took at most 2.5 ms. Small write-to-receipt median fell from
11.554 s to 0.877 s, and the small worker finished before either large worker
in every candidate round. The parallel large jobs took 9.29–16.12 s on the
baseline and 9.85–17.92 s on the candidate. The run allowed a third process
to compete for CPU, and ambient host load differed between the two sessions.
The data establishes the change in dispatch order under this workload. It
leaves the effect on large-job throughput and broad tail latency unmeasured.

| Round | Baseline small receipt | Candidate small receipt | Baseline hint to dispatch | Candidate hint to dispatch | Candidate small worker started before either large worker finished |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 14.809 s | 5.834 s | 14.381 s | 0.303 s | 14.332 s |
| 2 | 11.554 s | 0.877 s | 11.138 s | 0.301 s | 11.649 s |
| 3 | 9.598 s | 0.840 s | 9.194 s | 0.302 s | 9.452 s |

All 18 timed receipts from the two versions matched independent State
calculations. The three small State IDs were
`d17f1d6ed6ae2bbdf9830d4aa53a991a589dea2434d3686a3a19e5c95c6c0a85`,
`68735f7bb890a76a4febd50de871cc04cad798293008d46a93cd2a4c0e609066`,
and `5cff98480f117d2d2ec20fd08ea7f7c74301b8426b204f06bc25f6d31a32ca2c`.
The first candidate attempt spent more than 180 seconds in setup under
heavy desktop load. It recorded no timed edits. The successful run used
a separate 600-second startup limit, which excludes setup time from latency.

[Contention fixture](../../../python/tests/native_qualification/managed_save_contention.py)
· [Phase timers](../../../python/tests/native_qualification/managed_save_phases.py)
· [Scheduler regression](../../../python/tests/test_managed_service.py)

## Reproduction and checks

Use the qualified interpreter with the package's dependencies on its import
path. Set `SCRATCH` to a disposable location on local `noatime` Btrfs below
`/home`, `BASELINE` and `CANDIDATE` to the two `python/src` directories, and
`PROFILES` to an existing output directory when collecting cProfile data.
Use distinct CPUs for any independent load. The contention fixture emits
worker phase timings and exact State IDs as JSON lines.

```sh
q=python/tests/native_qualification
taskset -c 4 "$QUALIFIED_PYTHON" "$q/foreground_inspection.py" "$SCRATCH" \
  --baseline "$BASELINE" --candidate "$CANDIDATE" --files 256 \
  --repetitions 3 --profiles "$PROFILES"
taskset -c 4 "$QUALIFIED_PYTHON" "$q/foreground_inspection.py" "$SCRATCH" \
  --baseline "$BASELINE" --candidate "$CANDIDATE" --repetitions 2
taskset -c 5,6,7 "$QUALIFIED_PYTHON" "$q/managed_save_contention.py" "$SCRATCH" \
  --source "$BASELINE" --build-cpus 6 7
taskset -c 5,6,7 "$QUALIFIED_PYTHON" "$q/managed_save_contention.py" "$SCRATCH" \
  --source "$CANDIDATE" --build-cpus 6 7 --expect-overlap
```

The qualified native run passed all 81 affected tests across the managed
service, observation, attached observation, contextual CLI and managed
checkout. The first run had one failure in the new scheduler test because
its fixture repeatedly delivered hints for the same edit. The corrected
fixture delivers one hint and the complete rerun passed. Ruff, strict mypy
for the changed modules, and documentation link checks passed.
