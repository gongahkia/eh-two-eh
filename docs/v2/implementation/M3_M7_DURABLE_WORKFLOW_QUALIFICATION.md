# Managed restore and durable reference workflows

## Reboot and ignore protection

A KVM guest used a 512 MiB raw Btrfs disk and the admitted Linux x86-64,
CPython 3.14.8 and SQLite 3.54.0 runtime. After power-off and restart, the
kernel boot ID changed and the mounted disk still held the enrolled
attachment. Explicit Save refused the old binding. An obsolete restore Plan
refused to apply after rebind, then a new Plan reached Done with exact target
bytes and cursor. On a third boot, a Prepared restore fenced the next rebind
and the earlier Done receipt still replayed. The guest used no network
interface. The host laptop remained running.

The disposable guest probe is [rebind_boot_probe.py](../../../python/tests/native_qualification/rebind_boot_probe.py).
Run it with the same fresh path below a mounted Btrfs `/home` during each
guest boot, and cleanly sync and unmount after each run. It exercises
historical Done replay and tests that Prepared ownership fences a later
rebind. The scratch kernel, signed QEMU package evidence, disk and serial
records are under `/home/gongahkia/yc39/vm`. Bare-metal reboot, power loss
and authorized Recovery of an interrupted Prepared restore after reboot
remain separate qualification cases.

Managed restore binds the exact retained root and nested rule files.
Visible leaf exchanges, additions and removals are allowed in this scope.
A directory install or move requires the entire affected projection to be
visible and proof of complete physical membership for a moving image. A
rule file cannot be changed or moved by this mode. A hidden member refused
at preview, and an ignored file introduced immediately before rename
paused while preserving the original directory and file. Existing
before/after-rename interruption tests and explicit Recovery choices still
pass. Changing the rule set during in-place restore remains open.

## Managed resource checks

The rebound profile now admits managed capture and copy-out for 10,000
files and 100 MiB. It keeps the previous in-place proof bounds. A
disposable exact export reached Done with locator cleanup and matched all
10,000 files. With one extra file, the observer hit the path limit and
retained the latest Save and cursor. Initial capture took 14.768 seconds,
one edited-file capture took 12.195 seconds through `service-run --once`,
and copy-out took 98.398 seconds after a 3.945-second plan on this fixture.
The continuous watcher fixture captured twelve stable edits to one file,
verifying the exact State after each acknowledgement. It measured 9.651 s
median and 9.767 s nearest-rank p95 against the 5 s target. Other regression
work overlapped that run.

Managed workers now reuse a bounded set of admitted writer handles. They
recheck the store binding, marker and runtime on reuse and release handles
on eviction or a failed job. Connection admission still checks the
current schema and writer settings. Binary hashes still validate on each
runtime check. Source ID, compiler options and STRICT support are cached
for the exact SQLite build.

The normal ten-minute systemd idle fixture used **0.3395% of a core**
over 600.011 seconds, below the 0.5% target for this run. The two
repositories and three 1 KiB Spaces advanced all checked times without
new Saves or Save requests. The cgroup peak was 94,253,056 bytes.
The measured run overlapped other qualification work. Resource receipts
are under `/home/gongahkia/yc39` and `/home/gongahkia/yc39perf`.

## Durable local publication and acceptance

The fresh `reference-workflow` CLI profile retains a verified authority
history, agreed public basis, exact Save projection, and original publication
key. Reservation commits the unsigned intent and its State before signer
dispatch. A per-key process lock serializes signer calls. Publication verifies
the returned signature and exact pinned authority generation, then commits the
candidate and original result together. SIGKILL after signing and immediately
after COMMIT converged on the same result. Completed replay skipped the
signer. Two independent Topics for the same selected Save produced separate
record identities and the same State. An invalid detached signature refused
before the valid Option signature committed.

Use the ordinary `init`, `attach` and `save` commands with
`--profile reference-workflow`. The reference commands are:

- `workflow-pin-authority ROOT EPOCH_FILE...` verifies a bundle against an
  independently chosen root.
- `workflow-seed SPACE --save N --record ID` admits an agreed complete
  public basis. The selected Save becomes the public baseline.
- `workflow-reserve` takes an exact Save, Topic, basis, epoch, author and
  explicit path choices, and returns the exact signing bytes as hex.
- `workflow-publish` consumes a detached signature on the original key.
  The signing provider retains the private key.
- `workflow-offer RECORD DESTINATION` writes the signed candidate and its
  exact reachable packet for offline exchange.
- `workflow-receive SOURCE` verifies and retains an offer. Accepted branch
  and working files keep their previous state.
- `workflow-accept SOURCE --key KEY` takes the signed selection. The
  acceptance and exact branch update commit together.
- `workflow-status` shows the accepted revision and State.

The fixtures covered a truncated offer, an unsupported capability, a missing
object, source edits after reservation, exact receipt replay, and an acceptance
lost acknowledgement. This is the local reference wire. Public D4 registry
allocation, protected production custody, native clone and network exchange,
composed acceptance and repository reconciliation still require qualification.

Yeokcham, Git 2.56.0 and Jujutsu 0.45.1 also ran a local peer-selection case.
The receiving side verified the selected file and exact revision, retained
the old accepted head until deliberate acceptance, and kept the sender's
unselected bytes private. The earlier rotating SIGKILL handoff cases remain
part of the regression. The full matched agent comparison still needs native
sharing and acceptance, representative work samples, matched timing and CLI
friction measurements.

## Enforced review and archive history

The fresh reviewed-workflow API checks a root-signed exact roster and
required approval count against the current local authority checkpoint.
Decisions persist by exact request, candidate and policy. An author cannot
count toward approval. The acceptance transaction rechecks the policy and
decision generation. The fixture issued a signed withdrawal between
verification and COMMIT, observed a stale refusal, and reopened the
repository with no eligible acceptance. An active blocker survived a policy
update. The reviewer cleared its exact signed identity and approved in the
new context. Authority revocation blocked admission under the old
policy and historical acceptance remained replayable.

The fresh archive-workflow API pins the completed SQLite backup image and exact
Save roots in one transaction under the publication gate. The fixture advanced
the live Save after the backup finished and proved the pins and archived
cursor still matched the backup destination. The upload fixes the expected
manifest before verifying a signed receipt and reading the complete encrypted
closure. Missing ciphertext refused, and lost acknowledgements for preparation
and completion replayed their original results. Pins remain retained.
Recovery-key provisioning, installation on a fresh device, pending-operation
recovery and reclamation remain separate work.

## Regression evidence

The grouped and final focused receipts cover all 1,365 collected Python
cases exactly once, with zero failures, errors or skips. Ruff lint and
format, strict mypy, documentation links and whitespace checks passed.
The 35 predecessor schema files remain byte-identical. The testcase
audit and raw receipts are under `/home/gongahkia/yc39/final`.
