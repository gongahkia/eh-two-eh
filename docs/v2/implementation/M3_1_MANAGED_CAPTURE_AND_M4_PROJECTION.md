# Managed capture on the qualified Linux profile

The fresh `attached-managed-capture-v1` profile runs ordinary attached Saves from a foreground or systemd user supervisor. It adds managed registration, durable pause preferences and the last checked observation. The starting checkout was `9240b36`. Managed capture and supervision landed in `8d0318f` and `c0b4f4e`. Exact inline encoding is `d9dfe6a`. `7818118` verifies and syncs matching canonical objects directly during managed Saves, with create-only publication still used for absent objects. Periodic reconciliation with unavailable hints is covered by `6cc2875`. M4 scoped derivation landed in `20bc76a`. The existing local profile remains the default for CLI commands.

The supervisor starts with a full attached observation. Linux directory events schedule a fresh complete observation after 500 ms of quiet or within five seconds of a sustained burst. A periodic full pass covers lost hints and changes while the service is stopped. Two worker processes serve Spaces in due-time order. A dead worker is replaced, and the next pass reopens the store and uses SQLite recovery. A lock on the selected private runtime directory excludes a second supervisor using that directory.

| User-visible field | Evidence |
| --- | --- |
| Ready | The supervisor opened the configured stores and each registered Space completed its startup check or has a durable pause preference. systemd receives READY=1 from the supervisor. |
| Last Save | The last verified retained capture known to the managed worker, even when later disk state is uncertain. |
| Checked | A complete attached observation passed and its result was recorded. |
| Blocked | The current pass refused or the store was unavailable. The last verified Save stays separately identifiable. |
| Paused | A durable preference suspends scheduled capture. |

The attached observer shares the ordinary Space writer lease with restore through the Save transaction. A pending restore refuses before the scan, and a blocked Space does not reserve another Space's worker. An unchanged pass verifies the retained cursor closure without allocating another Save or Save request. A lost Save response is resolved under its recorded key. An incomplete Save can use a freshly observed matching snapshot. If its pinned input is incomplete and the current working State differs, managed capture reports the condition and retains the pending input. A later ordinary Save may change the Space preimage while the original pending roots remain retained.

## Local usage

Use the admitted interpreter and a separate managed store. Initialize with `yeokcham-v2 --profile managed --store "$store" --repository "$repo" init`, then use the ordinary `attach` command with the same profile. Add the attached Space with `managed-register "$space"`. The same prefix supports `managed-status`, `managed-pause` and `managed-resume`. Manual `save` and M2 operations use the same store API.

Run `service-run` in the foreground. It uses `XDG_RUNTIME_DIR` unless a private runtime directory is supplied through `--runtime-dir`. An additional repository can be specified with `--include-store STORE REPOSITORY`. For a systemd user service, use `Type=notify`, `NotifyAccess=main` and an `ExecStart` invoking the same foreground command with absolute paths. `service-run --once` runs one scheduled pass for each registered Space and exits with the aggregate result.

[Managed capture writer](../../../python/src/yeokcham/managed_capture.py) · [Supervisor](../../../python/src/yeokcham/managed_service.py) · [Architecture contract](../D2_PYTHON_ARCHITECTURE_RFC.md#10-managed-background-capture)

## M4 scoped derivation

The pure projection prepares the exact public State from a previously verified public basis plus explicitly selected retained private paths or deletions. It reads private tree metadata to prove the paths and their captured values, then reads and verifies only the selected content closure. It independently verifies the resulting State through the new trees, selected objects and public resolver.

Tests make unselected private leaf reads fail, compare the exact resulting tree and byte modes, and reject missing selected objects, overlapping selections, an unselected parent-file obstruction and inconsistent deletions. This is a content-only handoff for candidate admission. Durable private correspondence, signed record bytes, authority admission and publication remain M4 gates.

[Scoped projection](../../../python/src/yeokcham/public_projection.py) · [Publication contract](../D2_PYTHON_ARCHITECTURE_RFC.md#62-scoped-publication-and-private-continuation)

## Qualification and open gates

All 1,301 collected cases passed with exact testcase coverage, including 1,280 predecessors and 21 additions. The installed wheel passed 12 cases. The sdist and installed wheel matched all 108 source files, and the 32 predecessor schema files matched the starting checkout. Ruff lint and format, strict mypy, frozen operation vectors, ownership controls and documentation links passed. Checks used the admitted CPython 3.14.8 and SQLite 3.54.0 runtime on noatime Btrfs. Fixtures and receipts are under `/home/gongahkia/yc34`, including `qualification-summary.json`.

Disposable tests covered paused restore exclusion, a blocked Space alongside two successful ones, lost Save responses, worker and supervisor restart, nested native hints, periodic reconciliation without hints, full disk and both reused-object sync boundaries. Actual suspend, queue overflow, hardware power loss and the ten-minute idle budget remain unverified. Early fixtures caught an intentional-pause exit status and the tree reader display bound in a test. The corrections passed the final receipts.

The initial systemd fixture admitted 1,000 files totalling exactly 10 MiB. After the service reported Ready, twelve individual edits produced twelve exact completed history occurrences. Time from file close to durable checked metadata was 22.24 s median and 28.13 s p95 against the proposed 2 s p95 target. The unit's cgroup peak was 97,865,728 bytes. A second timing run exercised the exact small-file inline encoding shortcut. The four follow-up samples recorded 15.94 s median and 16.59 s nearest-rank p95 while regression work was running. That run remained above the two-second target.

A separate instrumented warm Save spent 21.36 of 22.98 seconds in retained object publication. The profile shows 4,009 fsync calls across the pass, accounting for 15.00 seconds in the instrumented run. It is a diagnostic sample. Direct reuse now checks exact canonical bytes and syncs each file and its directory. The four initial samples after that change measured 1.88 s median and 2.01 s nearest-rank p95. After predecessor and wheel tests finished, a 20-edit run on the same corpus measured 1.573 s median and 1.673 s nearest-rank p95, meeting the small-source p95 target in this run. The slowest edit took 3.956 s. Initial readiness took 9.843 s and cgroup peak memory was 97,746,944 bytes. These measurements cover this host and fixture. The ten-minute idle and medium-source budgets remain open.

The existing qualified limits are 8,192 entries and 64 MiB of source bytes. They exclude the roadmap's 10,000-file, 100 MiB fixture. The current attachment binding also refuses after boot or mount identity changes. The observation profile also refuses non-inert ignore rules. Larger observation, rebind policy, actual reboot and macOS/Windows qualification remain open. The first M4 signing and authority decision also remains open. M5–M7 retain their prerequisite evidence gates, including controlled native exchange, counterbalanced evaluation, and archive and review contracts.

## Follow-up qualification

The local CLI now exposes Space discovery, status, paged exact-Save diffs,
original-intent restore retry and explicitly confirmed Recovery. A disposable
three-Space trial used scripted participants. B acknowledged a Save, wrote later
bytes, then died by SIGKILL. A and C completed their own Saves. A reader replayed
B's original key, saved B's later disk bytes separately, and used the CLI to
copy out the older Save. The fixture checked bytes, symlink target, executable
mode, unsaved scratch preservation and all three cursors. The matched Git and
jj evaluation remains after verified sharing and acceptance.

[Agent commands and exact handoff](M2_3B33_COPY_OUT_RECOVERY_AND_LOCAL_CLI.md#agent-handoff-and-restore-recovery) · [Disposable trial](../../../python/tests/test_cli_agent_handoff.py)

On the qualified Linux/Btrfs host the watcher test saturated the actual inotify
queue while the fixture supervisor was stopped. A later write was found by
reconciliation and recorded as a second durable Save. A separate simulated wake
advanced the supervisor's boot clock while native hints were unavailable and its
next periodic scan was an hour away. Wake reconciliation found the missed bytes.
The headless namespace repeated the watcher, wake, handoff, scoped projection,
signer and Btrfs identity checks on the same host kernel and runtime. Actual
suspend, reboot and power loss remain unqualified.

A 600.021-second systemd user-service run over two repositories and three
1 KiB Spaces used 4.735 CPU-seconds, or **0.789% of one core against the
0.5% target**. The cgroup peak was 99,696,640 bytes. All three checked times
advanced with the Save and request counts still at three each. An instrumented
eight-pass run found repeated SQLite profile admission among the main CPU
costs. Managed reconciliation now takes the attachment and restore-owner
evidence from one short metadata read under the Space lease. A follow-up
profile confirmed one fewer metadata connection per pass. The ten-minute
budget still needs a passing post-change run on the same fixture.

A 10,000-file, 100 MiB test blocked at the path bound and retained the
previous Save. Qualify larger observations through capture and restoration
together. Meaningful ignore rules require scanner and in-place obstruction
tests under TC07 before admission.

The owner chose explicit rebind for newly enrolled Spaces. A descriptor-bound
Btrfs identity now reads the filesystem and subvolume UUIDs and checks the
file handle's object and subvolume against the open object. The stable identity
retains the handle's generation.
The disposable mount-namespace run observed a different mount ID, the same
stable witness for the original marker, and a different witness for a
replacement containing identical bytes. An existing attachment under the old
binding still refused a new Save. The next tranche needs durable enrollment and
a confirmed successor bound to the old seal and new native placement. Check
both ancestor chains, the root, metadata and marker, and the vacancy of the
original staging slot. Refuse an active restore under its Space lease.
Qualify commit interruption and replay before making the successor available
to native readers and writers.

The owner chose an external Ed25519 signer with V2-specific authority. The
scoped projection now binds an exact retained Save while separately identifying
selected public objects. Fixtures derive a continuation and an independent
option from the same public basis while the live files differ. A disposable
OpenSSL process signed exact bytes and libsodium independently verified them.
The provider refused altered input, domain or repository bytes, wrong signature
width and an unavailable signer. The signer receives exact bytes through a
provider callback. Freeze and qualify the typed V2 authority bundle, current
admission and fork handling, signed record encoding, and durable request/result
replay before enabling signed publication. M5 still requires exact capability
negotiation and verified staging and acceptance. [D4 protocol gates](../D4_BLOCKER_RESOLUTION.md#10-protocolschema-closure-and-exact-consumer-gates)

`history-verify` audits local retained State closure and detects missing and
corrupt historical objects while a newer cursor remains readable. A disposable
SQLite backup boundary test derives the earlier Save roots from a completed
backup destination while a subsequent Save commits in the source. Production
backup still needs durable pins from that destination, encrypted archive
coverage and fresh-device recovery. Review policy and reclamation remain
gated. [D4 backup rules](../D4_BLOCKER_RESOLUTION.md#11-sqlite-object-gc-and-backup-obligations)

Grouped source and focused runs cover all 1,315 collected Python test IDs.
The final 29-case headless rerun passed. Ruff lint and format, strict mypy
and documentation checks passed.
The receipts and disposable probes are under `/home/gongahkia/yc35`.
The native tests use the pinned CPython 3.14.8 and SQLite 3.54.0 binaries.
A separate distro remains unqualified. Docker socket access was denied
on this host.

## Managed rebind, ignore rules and collaboration follow-up

The fresh `managed-rebind` CLI profile supports durable enrollment and an
explicit successor for managed observation. Use it from initialization. After
attaching the Space while its original binding is valid, run
`rebind-enroll SPACE`. After a mount identity change, run
`rebind-plan SPACE --key KEY`, inspect its generation and confirm with
`rebind-confirm SPACE --key KEY --confirm ID`. Reuse the key and confirmation
if the reply is lost. `rebind-status SPACE` shows the recorded generation
and current managed placement. The original seal, marker and historical
receipts remain the source of attachment history.

Both ancestry chains, the bound root, metadata directory, marker and vacant
staging slot are verified against the enrolled Btrfs volume before activation.
A pending restore blocks a new activation. The real mount-namespace fixture
refused a same-byte replacement marker and killed the confirming process
immediately before and after SQLite COMMIT. The original key replayed one
durable generation. The service recovered from the rollback sidecar left by
the test and captured subsequent bytes. Ordinary Save and in-place restore
still use the original native binding. A real reboot and standalone Linux
environment remain to be tested.

Managed Saves now parse bounded root and nested `.yeokchamignore` files as byte
patterns. Parent exclusion stops traversal, nested rules can override parent
rules in reached directories, and malformed rules identify the source and line
while preserving the last Save. Managed copy-out publishes the exact retained
ignore-file bytes at an absent destination. In-place restore still refuses
active rules before writes. Extending it requires tracking and protecting
ignored paths through confirmation and native verification. CLI ignore
explanation remains open.

Two further ten-minute systemd runs measured **0.515%** and **0.621%** of one
core with the same two-repository, three-Space workload. Both exceeded the
**0.5% target**, and both advanced all checked times without extra Saves or
requests. The second run used the consolidated managed metadata read and
overlapped verification on the host. These samples do not establish a speed
improvement from the further consolidation. The 100 MiB and 10,000-file
round trip still needs a consistent larger profile for capture and restore.

The local reference authority bundle verifies root-signed V2 epochs against a
pinned root. It distinguishes historical key verification from new admission
and refuses a missing predecessor, revoked current key or authority fork.
The isolated public packet verifier accepts an exact authorized State and
refuses absent, corrupt or unrelated objects. Signed record and capability
wire formats, durable publication and native exchange and acceptance remain
open. The Git worktree fixture repeated the exact local process-death and
handoff scenario. The formal matched comparison still needs verified exchange,
acceptance and a jj environment.

The strict-freshness review evaluator consumes already verified review facts
and principal membership. It requires distinct current reviewers for required
policy, refuses incompatible concurrent reviewer decisions as approval, and
retains blockers until exact clearance. Signed onboarding, policy admission,
and the earlier-review opt-out remain open. The private archive reference
authenticates each bounded blob with libsodium XChaCha20-Poly1305 under an
explicit account, repository, epoch and purpose. A disconnected fixture
recovered an exact historical State from encrypted index and object bytes.
Durable archive pins, key wrapping, complete manifest receipts, real
fresh-device recovery and reclamation remain open.

Grouped and focused receipts cover all 1,327 collected Python test IDs. All
eleven copy-out test files passed a final rerun. Ruff lint and format, strict
mypy, documentation links and whitespace checks passed. The disposable runs
and receipts are under `/home/gongahkia/yc36` and `/home/gongahkia/yc36b`.
Docker socket access was denied and jj was unavailable in this environment.

## Native and archive hardening

Explicit Save and the managed supervisor now resolve the same confirmed
capture binding under the Space lease. Completed receipts still replay by
original key without reading today's working tree. A fresh mount namespace
verified subsequent explicit Save, ignore-rule filtering and exact replay.
A Save was interrupted after its intent committed. The fixture then
simulated a boot change. The original key refused different working
bytes and completed with the original State after confirmation and
reobservation.

A restore acquired Prepared ownership after rebind preview in the real
mount-namespace fixture. Confirmation and Save refused while that owner
held the Space. After cancellation two competing confirmations produced
one activation. New in-place restore work after any confirmed rebind is
fenced at intent, working-State retention, staging and Prepared. The
historical original seal and receipts remain readable. In-place restore
will need a Plan and native proofs bound to the new generation. Actual
hardware reboot qualification remains open.

Before a native restore rename, the executor now checks ignore files along
the affected ancestry and verifies the current inventories of both directory
images. Adding a rule in the root or the moving directory at the before-rename
hook paused the operation. The original directory, its symlink, and the
private replacement stayed in their original slots. The qualified profile
still refuses active ignore rules before an in-place restore. Enabling more
requires binding exact rules and protected ignored paths to the preview and
preserving them through pre- and post-move verification.

The fixed-source idle rerun used two repositories and three 1 KiB Spaces
for 600.031 seconds. It used **0.528% of a core** against the **0.5%**
target with no additional Saves or requests. Regression and large-tree
fixtures started after that window. The managed worker now reads inputs
from the verified read-only image and falls back through the admitted
writer when a journal requires recovery.
The follow-up window used 600.019 seconds and **0.548% of a core**, with
the Save and request counts still unchanged. It overlapped regression
and large-tree verification. The 0.5% target remains open, and the two
windows do not establish a speed improvement.

A managed capture at the existing limit retained 8,192 files and 64 MiB.
Exact copy-out reached Done and the probe compared every output file's
bytes. Capture took 15.691 seconds, planning 5.780 seconds and copy-out
142.576 seconds in this functional run. The 10,000-file, 100 MiB expansion
hit the source path bound and retained the original cursor and State.
In-place preview at 8,192 files exposed a separate limit in the frozen
restore observation encoding. The planner now checks the initial and
intermediate item counts before building the private stage. The same large
in-place fixture refused at that check and kept the live edit and cursor.
Copy-out remains available at that size.

Reference authority updates now require incoming signed history to
include every locally recorded authority head. A fixture reopened the
local trust row from SQLite. Valid older and sibling proofs could not
bypass the recorded revocation, and a known fork could not be omitted.
Historical key verification still works. Production receipt and policy
admission must supply this checkpoint from their own durable authority.

The archive verifier checks an independently expected history against
the acknowledged encrypted manifest. It verifies the exact completed
SQLite backup image and the entire object closure of every listed Save.
The fixture refused a changed manifest identity, missing historical bytes,
missing or wrong metadata, corrupt ciphertext and unrelated objects.
Production receipt verification, durable backup pins, key wrapping and
fresh-device recovery remain gates for automatic reclamation. The current
verifier covers retained Save history.

All 1,336 collected Python test IDs have passing grouped and focused
receipts. Ruff lint and format, strict mypy, documentation links and
whitespace checks passed. Fixture and benchmark records are under
`/home/gongahkia/yc37` and `/home/gongahkia/yc37b`.

## Rebound restore and reference workflows

Initialize a fresh local store with `--profile managed-rebind-restore` to use
generation-bound in-place restore. Enroll the attached Space before its
native identity changes. Confirm the exact rebind plan and then create a new
restore plan for that generation. Plan history continues to resolve against
its recorded generation. Active Prepared ownership still blocks rebind.
A real mount namespace changed the native mount binding. The fixture
replayed an earlier Done receipt, refused an obsolete unapplied Plan and
completed the new Plan. Same-key replay returned Done with the final bytes
and cursor. A hardware reboot and mount cycle still needs its own fixture.

The same profile can exchange existing tracked files when the working and
target States retain identical active bytes in the root `.yeokchamignore`.
The observer parses the bounded rule file and prunes ignored paths. Active
nested rule files and actions that add, remove or move directories, install
or remove leaves, or edit rule files are refused in this mode. Preparation
and Recovery reobserve the exact scope. The executor checks the affected
ancestry and both native slot images at the rename boundary. Disposable
fixtures preserved an ignored regular file and a FIFO with their original
inodes. SIGKILL immediately before and after rename replayed the exact
pair to Done. A rule introduced just before rename paused the operation.
Keep current files and Restore safety State each reached Done under
explicit confirmation after checking that the original rules were restored.
Both Recovery runs replayed the same result and retained the ignored file.

`ignore-explain SPACE PATH` runs on the managed profiles. It returns the
winning rule file and line, plus the raw matched path in hexadecimal.
The command stops at an ignored ancestor. Use `--directory-if-missing` for
a prospective directory when the path does not yet exist.

Reference candidate signing binds the repository, Topic, exact predecessor,
direct Accepted or Revision basis, projected public State, changed scope and
author epoch. The fixture started with an acknowledged Save and an unsaved
later edit. Isolated receipt required the retained authority heads, a valid
signature, exact packet closure and independently derived changed scope.
Direct-basis acceptance used a separate ACCEPT grant and refused to
substitute another revision with identical result bytes. Public CBOR and
capability formats, durable outbox and admission, composition-based
acceptance, atomic branch advancement and native exchange remain D4 gates.

Yeokcham, Git 2.56.0 and Jujutsu 0.45.1 each passed three local
interruption-and-handoff cases, rotating the interrupted participant across
three separate workspaces. The fixtures checked exact acknowledged bytes,
executable mode and symlink after SIGKILL. Later work remained recoverable
and the other two acknowledged revisions stayed intact. Jujutsu ran from a
Linux binary verified against the upstream release digest. The full M6
comparison still needs verified exchange and acceptance, matched timing and
counterbalanced workloads. [Jujutsu 0.45.1 release](https://github.com/jj-vcs/jj/releases/tag/v0.45.1)

Review fixtures verified a signed roster against the pinned repository,
authority epoch and roster identity, and verified the exact request, version,
context and author set in a device signature. Two devices for one principal
counted as one reviewer. The archive fixture verified a signed completion
receipt against a locally expected account, repository, epoch, generation and
manifest, then read back every encrypted blob for the exact saved history.
An older or re-scoped receipt, or a missing ciphertext behind a valid receipt,
refused. A new recipient process unwrapped the epoch key with a separate
fixture recovery key and verified the completed metadata and both Save
closures from the encrypted artifact directory. Persistent policy admission,
durable archive pins, recovery-key provisioning and custody, and installation
on a fresh device remain open.

The new profile's compact observation keeps the exact native kind and handle
per entry and records shared mount scope once. A flat 8,192-file, 64 MiB
fixture planned an exchange of one edited file, reached Done and compared all
8,192 files byte for byte. The initial and follow-up applications took
132.776 and 156.697 seconds while other qualification ran. A separate exact
copy-out of the same corpus reached Done with locator cleanup and checked
every file. The 10,000-file, 100 MiB extension still hit the source path
limit and retained the same Save and cursor. It did not reach the
medium-source capture timing workload.

The runtime now reuses digests only for unchanged root-owned SQLite
binaries in the approved system library directories. Each access verifies
the open descriptor and path stamp. The mount validator still rereads
mountinfo and selects the deepest path-component match. A host-table
comparison found the same result for 96 paths, including mount boundaries
and sibling prefixes.

The two 600-second systemd windows used three 1 KiB Spaces across two
repositories. The first used **0.629%** of one core. After the mount
matching change the repeat used **0.556%** of one core and peaked at
96,481,280 bytes of cgroup memory. Both advanced all checked times with
no new Saves or Save requests. Other fixture work overlapped the
windows. The 0.5% idle gate remains open.

Grouped and final focused receipts cover all **1,357** collected Python
cases exactly once, with zero failures, errors or skips. Ruff lint and
format, strict mypy, documentation links and whitespace checks passed.
All 34 predecessor schema files matched their starting bytes. The native
fixture used the admitted runtime on the existing Linux/Btrfs host.
Access to the Docker daemon was denied, so the namespace run shares the
host kernel. Records are under `/home/gongahkia/yc38`,
`/home/gongahkia/yc38measure` and `/home/gongahkia/yc38perf`.
