# Team bootstrap and Linux recovery qualification

The tested source is `b96b0715766078478389425b89b994fcd76928cc`. The host
and guests ran Linux x86-64 `7.2.15-4-omarchy`, CPython 3.14.8 and the
admitted SQLite 3.54.0 binaries. The host used an Intel Core i7-1355U
and local Btrfs under `/home`. QEMU/KVM guests had private Btrfs disks
mounted with `noatime` and tmpfs at `/tmp`. The probes ran as an ordinary
user. The host stayed running.

## Team setup and privacy

Two disposable OpenSSH agents supplied the publisher and reviewer keys.
Starting from a populated private Save, the CLI initialized the signed
authority, empty accepted branch and one-approval policy. An independent
workspace cloned the invitation and started empty. Private bytes were absent
from the revision offer, and independent working files survived acceptance. The test verified the
selected text patch, blocked premature acceptance, recorded the
reviewer's approval and replayed acceptance. Repeating setup after
acceptance returned the original genesis and preserved the current head.
Conflicting setup, competing initializers, a missing signing identity and
a pre-existing custom authority were also exercised. Process kills on
either side of the SQLite commit left either zero or all five initial
authority, branch, basis, policy and head rows.
[Two-peer CLI test](../../../python/tests/test_contextual_collaboration.py) ·
[Atomic initialization tests](../../../python/tests/test_team_init.py)

## Recovery across boots

An earlier candidate could adopt an existing directory and save its files
without enrolling its native binding. After a real reboot, the CLI refused
both the purge and the rebind needed to continue. Adoption now enrolls the recorded Btrfs volume
in the same transaction as activation. The corrected CLI also recovered
the earlier candidate's on-disk project after another reboot. It verified
the retained volume and marker, confirmed the successor binding, finished
the interrupted purge, replayed it and restored the displaced bytes from
the archive. A copied marker and a different volume both failed enrollment.
[Workspace rebind commands](../CLI_WORKFLOWS.md#resume-a-workspace-after-reboot)

Four cold boots of one persistent guest disk ran the interrupted-restore
probe on the final candidate. A separate workspace on that disk exercised
archive-backed stage retirement through the public CLI.

| Guest boot ID | Verified transition |
| --- | --- |
| `4b677e52-5d16-4cc7-9bcc-a0c7ffd150f4` | Killed the restore writer in Applying and the purge writer after stage quarantine. |
| `e6170913-9fcb-49ff-908d-0f36b4f86b85` | Completed Keep current in one workspace, interrupted a Safety move in another, and killed the purge writer after deleting one stage member. |
| `c0750640-0275-4293-972f-74ab56248c85` | Replanned Safety around a later private edit. Completed and replayed the partial purge, checked the original live file and recovered displaced bytes from backup. |
| `8a159294-1a9d-4186-8833-4341660d5cb1` | Completed and replayed the second-generation Safety decision. The probe checked the bytes and native identities of the original and later displaced entries. |

On each boot, the persistent-disk probe ran `interrupted_boot_probe.py`
with the same directory and `--replan-safety`. A second directory ran
the default Keep current case on the first two boots. The purge used a verified archive, a
quiescent workspace and explicit `--confirm-quiesced`.
[Interrupted boot probe](../../../python/tests/native_qualification/interrupted_boot_probe.py) ·
[Stage retirement tests](../../../python/tests/test_restore_stage_retirement.py)

A separate fresh guest received the encrypted archives, recovery keys and
independently recorded receipt pins. It had no source store or signing
private key. Each case recovered twice, attached the resulting reference
and compared file bytes with a digest recorded at the source.

| Recovery case | SHA-256 of recovered file |
| --- | --- |
| Private Save in a linear history | `06f6026229cc88ab1b84c35ea86c4b9e0151d85f13be0a1a87fd7c7aa17a20b5` |
| Unsaved bytes displaced by a completed restore | `b70031280391c3ed2cb3386008853994d66a96ec057d134b8592d15356df394d` |

The first fixture preparation also exercised the documented refusal of a
whole-history import from a nonlinear cursor. The final fixtures used a
linear history for whole-history recovery and an exact operation and State
for the displaced bytes.
[Fresh guest probe](../../../python/tests/native_qualification/cli_archive_probe.py) ·
[Archive CLI tests](../../../python/tests/test_cli_backup.py)

## Automatic Save latency

The candidate **missed the 5.00 s nearest-rank p95 gate** in both full
runs on this host. The first run had a median of **2.60 s** and a p95 of
**7.53 s**, with two of twelve edits over five seconds. The repeat had a
median of **5.31 s** and a p95 of **7.00 s**, with nine edits over five
seconds. All 24 matching durable receipts passed their independent State
checks. With twelve samples, the nearest-rank p95 is the slowest edit.

Each run used 10,000 distinct files totaling 104,857,600 bytes. The
measurement starts at file close after watcher readiness and includes
debounce. Two earlier trials reached the default 180 s cold initialization
timeout under host load and produced zero warm samples. The probe now
accepts `--setup-timeout` and records its value. Both full runs used
600 s for that initial step. The fixture, timed interval and acceptance
threshold stayed the same. Repository tests and guest jobs had finished
before the timed runs. The scratch parent excluded desktop indexing.

From the checkout root, set `BTRFS_SCRATCH` to an existing directory on
the qualified mount and run the probe.

```sh
PYTHONPATH="$PWD/python/src" .venv/bin/python -B \
  python/tests/native_qualification/managed_save_latency.py "$BTRFS_SCRATCH" --setup-timeout 600
```

Host mount options were `rw,noatime,compress=zstd:3,ssd,discard=async,space_cache=v2,subvolid=259,subvol=/@home`.
Each row gives the raw elapsed seconds to the same independently computed
State in the two runs.

```csv
save,first_seconds,repeat_seconds,verified_state
1,2.347825988996192,3.214615020995552,05e11ad20f69a66563c91b03736debfc097bdbb97e02c8025979d676859ea401
2,2.3555763389958884,2.8220939240054577,b2ccca654619415694b8516d454566d443a6734f72c38308749bf46df5486e63
3,2.3859544150036527,5.40587731100095,ee1aaca343f342794d9731d0834c7642bc5510e99d7f5fb005985b31c6e4452b
4,2.367972366999311,4.38061765999737,c43eaca8e40a05fdb4508244e8c9c264311d3ea40c03adb1a52962d8921fd8c6
5,2.3831080259988084,5.207012024002324,ddf3edc56d4a72971b1b0d63a7a7ed76fb9371fd053a83d2ca47085a6792907e
6,2.5104003489977913,5.08485380300408,8e932b4ae785f099a27047adbf8655be3e39e5b82db8fa35ef559070d856d5d9
7,2.6916401749986107,7.004039254003146,dff6f5e8f7a4cc483c311d0e9840c88aab1fa9b0e8110e4493a9ff82de77f4f9
8,3.362561640002241,5.906581987997924,7f3ccd3b0c25287d39660af0c9aa36f8bb4333185980f093766c9e8e139b3edd
9,4.505930396997428,5.697227294003824,b4d6f68ab49bfbcab7cb15c2ec5d06f231c5e07a515979cc568ff0a0a44fbfd8
10,4.664471858995967,5.1450329380022595,9dcbf1e41751cfee2d09feeca5425efd668ae923e301c271b23245c6417d5c10
11,6.458005423999566,6.9479179279951495,4e840b84a5f4293777896a4b5c8994870a5a10f9b432743a39a36a7a1f269237
12,7.525900995002303,5.6092114049970405,3c78c86e540a10931c1bfdee9374c8316cc2ddf8efc93b29765c5b75e8e917e7
```

A separate three-edit diagnostic timed the service worker on the same
fixture. The worker used 2.40–4.84 CPU seconds during 2.49–5.11 seconds
of reconciliation. The two filesystem observation passes and immutable
object publication both consumed substantial time. The table uses wall
seconds except in the CPU column. Publication includes verification and
sync of existing objects.

| Edit | Snapshot | Recheck | Object publication | Reconciliation | Worker CPU |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 1.65 | 0.75 | 1.62 | 5.11 | 4.84 |
| 2 | 0.99 | 0.43 | 1.37 | 3.62 | 3.51 |
| 3 | 0.74 | 0.35 | 0.88 | 2.49 | 2.40 |

These phase timings came from instrumentation outside the two qualification
runs. They locate work for performance engineering. I cannot verify a
single cause for the tail latency. [Latency probe](../../../python/tests/native_qualification/managed_save_latency.py)

## Regression and usability evidence

Pytest collected and passed 1,436 tests, plus six subtests, in 719.61 s
with three workers. The JUnit report contains 1,436 distinct case names,
zero skips, zero failures and zero errors. Python emitted five
`multiprocessing` deprecation warnings from deliberate fork-based process
interruption tests under the threaded runner. The earlier regression run
was stopped after 788 passes when the reboot defect changed the candidate.

Ruff lint and format checks, strict mypy, documentation links and both
workflow shell suites passed. The project build produced a source
distribution and wheel. A fresh virtual environment installed the wheel.
Outside the source checkout, its CLI initialized a populated project,
created a signed invitation and cloned an empty shared tree. A preliminary
non-isolated build lacked setuptools. The documented isolated build
supplied its declared build dependency and passed.

The two-peer simulation exercises the CLI and verifies bytes and signed
decisions. The independent newcomer task in the definition of done remains
open. [Acceptance criteria](../V2_DEFINITION_OF_DONE.md)

## Follow-up backup recovery drill

A low-reasoning agent used a fresh wheel installation of `8cbf62d`,
the CLI guides, an encrypted archive, its offline recovery key and
independently recorded pins. The source store and signer had been removed.
The reviewer recovered the selected earlier Save and attached its
reference in a separate checkout on the same Linux/Btrfs host. All CLI
commands succeeded on the first attempt. The checkout matched the pinned
State, independently recorded file hashes, executable bit, symbolic
link and empty directories. A separate invocation with a wrong manifest
pin returned an integrity error before creating a store.

The reviewer used the printed starting point and State ID to connect the
original Save 1 to Save 0 in the new checkout. The guide now explains
that numbering at the recovery command. A focused run passed 37 CLI,
archive, restore-preparation and terminal tests, including recovery from
a stale restore confirmation. [Recovery guide](../CLI_WORKFLOWS.md#encrypted-backup-and-recovery)
