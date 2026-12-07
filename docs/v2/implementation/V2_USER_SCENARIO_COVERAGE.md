# Yeokcham user scenarios and distinct-key trial

The user-facing goal is to capture private work, retain alternatives, and
share or restore only the exact work someone chooses. The supported setting
is the qualified Linux x86-64/Btrfs profile. This matrix covers the major
ways that people, agents, workspaces and devices enter or leave that
workflow. Coverage of a named case applies to the described fixture.
[Product goals and release criteria](../V2_DEFINITION_OF_DONE.md)

## Distinct signing keys, offline work and offboarding

Three low-reasoning agents used only the CLI, guides and handoff material
for their tasks. Alpha and Beta cloned the same accepted record into
separate Stores with separate SSH keys. They proposed conflicting weekdays.
Beta also changed a binary file. Each kept private notes. A third agent
identified the conflict, approved Alpha's Friday revision by itself and
prepared an acceptance intent. The text preview showed the change by line.
The binary preview showed different content IDs.

The trial used code at `03f371a`. A separate authority root signed the two
epochs and their review policies outside the ordinary CLI using the test
signing fixture. The operator installed the signed inputs with
`workflow-pin-authority` and `workflow-policy`. At that revision, multiple
publisher keys and offboarding required prepared governance material.

| Condition exercised | Result |
| --- | --- |
| Different keys sign Alpha and Beta's offers | The verified signatures bind two exact records to two distinct public keys. Both start from the same accepted record. |
| Receipt is pinned to the other offer's ID | Receipt fails with an integrity error. |
| Beta approves Beta's own proposal | The decision can be recorded. It leaves the independent review requirement outstanding. |
| Acceptance uses a socket holding the wrong key | Signing fails. |
| The root pins the new authority before updating the review policy | Review fails closed until the current signed policy is installed. |
| Previously prepared Friday intent is presented after offboarding | The old epoch is refused. |
| Previously received Alpha artifact is replayed | The original receipt is returned. Under the new policy the removed author has no current review principal. |
| Disconnected Alpha edits and publishes to the authority it last knew | The local Save survives. Alpha can still create an old-epoch offer, and a peer with the old epoch can receive it. |
| A recipient with current authority receives that offer for the first time | It refuses old-epoch admission. |
| A stale peer receives the signed update and then an older signed bundle | The update succeeds. The older bundle cannot roll back the authority it now knows. |
| The revoked key and an ungranted key try fresh publication at the current epoch | Both are refused and no offer is written. |
| Beta publishes again under the current epoch and gains fresh independent review | Monday and the binary change enter one accepted record. A retry returns the same receipt. |
| Fresh checkout after acceptance | It matches the accepted text and binary bytes. The reviewer keeps the original working files and unsaved note. Alpha keeps the offline Save and both contributors keep their private notes. |

The first blind reviewer could infer an author's identity from the handoff
label. The preview lacked a key fingerprint. In `9f34e4b`, human previews
show the verified OpenSSH fingerprint beside each exact revision ID. A
fourth agent matched both unlabeled records against `ssh-keygen -lf` and
recognized the conflict. At the time, the review-policy refusal also hid
the single-revision preview for a removed author.

The operator driver made 35 checked CLI invocations, including 11 expected
refusals. The signing and review
change passed 22 focused tests, Ruff, strict mypy and documentation link
checks. The two actors and two reviewer tasks used independent sessions and
disposable Stores on one host. Offline exchange was simulated by withholding
the signed update from Alpha and a stale peer.
[Authority proof tests](../../../python/tests/test_authority_bundle.py) ·
[Review workflow tests](../../../python/tests/test_review_workflow.py)

## One-machine pilot with ten publisher keys

The operator used ordinary CLI commands and a separate authority and reviewer
key. Each publisher had its own checkout, Store and OpenSSH agent on one
Linux x86-64/Btrfs host. Ten publishers shared competing delivery text and
ten independent files from private Saves. A workflow test also submitted a
binary conflict and competed over deleting a directory versus editing a child.
[One-machine CLI test](../../../python/tests/test_team_conflict_pilot.py)

Four low-reasoning sessions handled setup, two publishers and integration
review with only the installed CLI, guides and handoff files. Eight other
publishers used the same CLI through a fixture driver. The reviewer received
20 offers, accepted one Friday delivery revision with all ten checklists,
and verified the eleven files in a fresh checkout. It found two identical
Friday proposals signed by different contributors only after inspecting the
revisions separately. The preview now shows short single-line alternatives
alongside the signed record IDs and still supports full individual diffs.
An independent retest identified the duplicate Friday and Wednesday
proposals in one grouped preview, then completed the offline revocation and
refresh workflow using the guide.
The installed-wheel trial used Linux 7.2.15 x86-64 with Btrfs, CPython
3.14.8 and SQLite 3.54.0. Membership commands landed in `89ae8aa`, trailing
JSON compatibility in `2cd6d93` and conflict previews and their regression
coverage in `152d32f`.

On `152d32f`, `make test` with eight pytest workers and Jujutsu 0.46.0
passed 1,442 tests and six subtests. `make lint`, `make docs-check` and
`make build` passed, and the installed wheel's 166 Python modules matched
that commit. The first native run exposed an incorrect assertion about
the terminating newline in a patch entry. The final run includes the
corrected assertion and the one-machine workflow.

| Selection or interruption | Evidence |
| --- | --- |
| 3, 4, 5 or 6 competing edits | The preview lists conflicting paths and the exact revisions that changed each one. No acceptance intent is written. |
| 7, 8, 9 or 10 competing edits to one path | The preview gives the affected path and competing change count and asks for a smaller selection or revised proposal. The six-change limit is per path. Short single-line text alternatives remain inspectable. No acceptance intent is written. |
| One chosen delivery revision plus all ten independent files | The reviewer approves that exact selection and accepts it as one record. A retry returns the same receipt, and an independent checkout verifies the result. |
| Add and revoke a publisher through normal commands | Authority and review policy advance together. Repeated commands are idempotent at the same membership. Tests kill the process on both sides of the revocation commit. |
| A disconnected publisher makes an old-epoch offer | A peer with the old epoch can receive it. Updated peers refuse first admission. After refresh the stale peer can still inspect an already received offer, with an explicit refusal to prepare acceptance. |
| Deliver a signed membership change and retry it | An existing checkout receives it with the independently communicated reference. It refuses rollback and fresh publication by the removed key. A retained publisher shares again and gets fresh review. Private files survive. |

Disconnect and reconnect were simulated by withholding and then delivering the
signed invitation. This exercise used one operating-system account and local
file exchange. It leaves real network interruption, separate-account
administration, independently delivered human trust references and a
week of routine team use for future qualification.

To reproduce the scripted trial on the qualified Linux profile, use a short
scratch path on the same Btrfs filesystem so that the SSH agent socket
paths fit.

```sh
pilot_scratch=$(mktemp -d "$HOME/yt.XXXXXX")
.venv/bin/python -m pytest --basetemp="$pilot_scratch/t" \
  python/tests/test_team_conflict_pilot.py python/tests/test_team_init.py
```

## Fresh-user audit for a newer invitation

Each participant started with a new packet, the same task, the installed
CLI, and the public guides. The brief named the old checkout, the invitation,
the trust reference, and the change to propose. It supplied neither a command
sequence nor a hint about previous users' results. All packets used separate
disposable Stores and provisioned signing identities on the qualified host.

At `fd6e899`, the first participant received the invitation, then cloned it
to open the Friday schedule. All eight CLI calls succeeded. Inspection of the
signed offer showed that it still used Tuesday's accepted record. The receiving
reviewer could retain the offer, but preview required a new choice because the
offer used the wrong base. The participant's original working files remained
byte-for-byte intact.

`ead7c08` binds a publication to the accepted record used to open its
checkout, including when an exact private Save from it starts another Space.
An existing publication key still refers to its original intent.
`3dfd8eb` distinguishes the invited record, the Store's locally selected
accepted record, and the base used for publishing from a checkout.

The next participant cloned directly and published the checklist against
Friday's record. Their first signing attempt used a relative agent socket.
They retried with an absolute path. A separately briefed reviewer previewed
the one-line addition, accepted it, and verified the shared files in a fresh
clone. Both original checkouts retained their private work byte-for-byte.
`30b1978` exposes the absolute path requirement in signing command help.
In the final repeat, the publisher opened the invitation, saved, and
shared on the first attempt. They initially guessed the executable name
`yeokcham` and then found `yeokcham-v2` in the packet. The team accepted the
offer. Inspection of the stored accepted snapshot verified the Friday
schedule and the checklist addition as its only project files.

The native regression is
[`test_share_uses_clone_base_when_local_shared_selection_is_behind`](../../../python/tests/test_team_conflict_pilot.py).

## Reviewer catch-up and installation audit

Two new reviewers got the same task and guides with no command sequence.
Each fixture started the reviewer on Tuesday, supplied a signed invitation
for Friday, and supplied a checklist proposal based on Friday. Each
fixture represented one reviewer using two Stores with the same signing
identity. The fixtures and their signing identities were independent.

On `ab814ac`, the reviewer made 20 CLI calls. Two previews refused before
the reviewer selected the received head, and an intent export needed an
explicit authority epoch. The reviewer completed the workflow with signed
reconciliation and verified the exact checklist and schedule in a fresh
clone. On `45dc75a`, the repeat took 10 CLI calls with zero refusals. The
reviewer followed `catch-up` guidance, selected Friday, previewed the
one-line change, accepted it and verified the handoff in a fresh clone.
Both original checkouts and their private notes survived byte-for-byte.

The catch-up command uses the existing signed reconciliation transaction.
The regression checks missing reviewer authority, stale record selection,
exact replay, unchanged private working files, and subsequent approval
and acceptance. A separate fixture checks refusal when multiple accepted
heads compete. [Catch-up workflow](../CLI_WORKFLOWS.md#review-and-accept-shared-work) ·
[Divergent heads fixture](../../../python/tests/test_governed_reconciliation.py)

A third new user installed a supplied wheel into a fresh virtual
environment and created separate Ed25519 identities and SSH agents. They
initialized two Stores, accepted a one-file checklist, and verified its
exact bytes and the absence of the private draft in a fresh clone. They
needed no retries or external search. They inferred the wheel install
from the available artifact, so the install guide now shows the offline
wheel command. All three audits ran on the same qualified Linux host with
local files carrying offers and trust references. [Install guide](../../INSTALL.md)

## Synthetic dispatch team pilot

The dispatch fixture started with 45 signed acceptances and 79 shared files,
including a binary asset. It gave returning contributors checkouts from two
earlier points in the same repository. The public packet supplied a task,
the available handoffs, and product guides. It omitted command sequences and
results from other sessions. Independent agents ran at low reasoning on
the qualified Linux host, with separate checkouts and Stores.

Four returning contributors reproduced their chosen edits from older
checkouts. The exact offers kept the newer Friday schedule and site-lead
wording, and each contained only its requested change. The reviewer
selected the received head, found the amber and blue conflict, and accepted
blue with those four contributions in one record. The unselected amber
revision remained independently inspectable.

A publisher could check the local diff but could not preview the signed
revision while local shared review was behind. Commit `a7e07bf` adds
`preview RECORD --published` for inspecting the signed change against its
publication base. It uses historical signature verification, requires a
single retained revision, and refuses intent-writing and signing options.
The guide now describes reapplying selected private edits to newer shared
files. The CLI help identifies the offer as a file.

In the next wave, a fresh agent recovered a trailer-seal instruction from
an exact private Save and used the new preview to check its published
contents. A read-only agent cloned early, current and launch history and
inspected the amber revision while the accepted launch checkout retained
blue. Another agent handed off an exact private Save containing the
temperature-logger change. The fixture operator signed that one path from
a separate Space continued from the handoff. A second reviewer accepted
both follow-up proposals together and verified the resulting checkout.
The sealed-tote item from the previous round survived, as did the six
returning contributors' original checkouts and both reviewers' notes.

Three agent runs declined to use a delegated signing socket. The fixture
operator signed the blue and temperature-logger proposals with disposable
keys. These refusals occurred in the agent sessions before a signing
command reached Yeokcham. [Publication and review guide](../CLI_WORKFLOWS.md#share-paths-from-a-save) ·
[Signed preview regression](../../../python/tests/test_team_conflict_pilot.py)

There were 14 separate agent sessions, including both review rounds and
the final recipient. The fixture driver used the production Store API to
extend the same shared history to 100 signed acceptances. A fresh agent
cloned that history and reported the accepted shift instructions without
retries. An independent check counted 100 review receipts and 101
accepted records including genesis, verified Save 0 against the signed
archive head, and matched all 80 project files by SHA-256. The final
clone took 11.551 seconds on this host while the native suite was running.
The fixture used small files and local artifact exchange.
On `a7e07bf`, `make test` with eight pytest workers passed 1,444 tests
and six subtests. Lint, strict type checks, documentation links, workflow
checks, and the wheel build also passed.

## Signing handoff retest

Commit `27cecc3` lets a contributor reserve publication with
`share --prepare` using the publisher's public key. The operator can
inspect the immutable proposal using its publication reference, then
sign that exact proposal with `publish`. Both roles use the same local
Store. The outbox and signing code retain the existing authority and
replay checks. [Signing handoff guide](../CLI_WORKFLOWS.md#hand-off-a-publication-for-signing)

Four independent low-reasoning sessions used the public guides and their
assigned tasks. Two drafters prepared separate stock and label proposals
while the publisher socket was absent. A new maintainer inspected both
from outside the checkouts and selected only the temperature-logger item
in the stock proposal. The signing operator published that exact reference
after the stock drafter had saved a later private change to the same file.
The label proposal stayed unsigned.

An independent recipient verified the same one-line stock diff through
both the review and published previews. The operator approved and accepted
it, then checked a fresh clone. The stock instruction was present, the
label remained blue, and the later edits and private notes stayed in
their original checkouts. The drafters, maintainer and recipient needed
no CLI retries. The maintainer corrected one relative file lookup.

The regression exercises a changed Save under the same key, a tampered
reference, the wrong signing socket, authorization revoked before signing,
and an exact retry of an already signed proposal.
[Handoff regression](../../../python/tests/test_contextual_collaboration.py)

## Carry and reconnect pilot

Six fresh low-reasoning agent sessions received only their role, the
public guides and the files needed for their role. The contributor brought
a checklist addition and a deletion onto the newer Friday version. The
original checkout retained its unsaved note. The first human-readable carry
preview crashed and the contributor used JSON. A fresh agent then resolved
the delivery conflict and confirmed the corrected human preview without
needing JSON. [Carry regression](../../../python/tests/test_contextual_cli.py)

A signing-desk agent found both unsigned handoffs in the inbox and
identified the correct one by inspecting its exact changes. The reviewer
received the proposal, compared it with the trusted Friday base, and left
an exact decision for the signing operator. Supplying a trust-file path to
`--trust` caused one retry. The final recipient used the new `--trust-file`
option for both invitations on the first attempt. [Inbox and review guide](../CLI_WORKFLOWS.md#resume-signing-and-review-with-the-inbox)

Two independent Stores on one Linux machine accepted Friday and Wednesday
from the same base before exchanging either version. The local HTTPS server
dropped the connection while serving the second missing object. The failed
receipt left the known head unchanged. A retry with the same trust reference
skipped the object already retained and fetched the missing one. Both Stores
then knew both heads. An agent used `reconcile` to identify the two wordings
and prepare the exact Friday proposal. A different team key approved the
proposal before the accepting key signed it. Acceptance replay returned the
same record, the other Store caught up, and a third fresh Store cloned the
agreed State. Original project files and private notes passed byte checks.
The two Stores shared the fixture's authorized accepting identity. The
transfer used loopback HTTPS with a pinned certificate. [Reconciliation guide](../CLI_WORKFLOWS.md#join-versions-accepted-independently-while-offline)

### Receipt and checkout timing

Compared `6fa1373` with the optimized tree on the same qualified Linux
x86-64 host, CPython 3.14.8, SQLite 3.54.0 and local `noatime` Btrfs. These
are median elapsed times in seconds after CLI module load. A fresh Store
had no retained objects. A warm clone created a new checkout using a
Store that already held the offered history. The filesystem cache was
left to the operating system.

| Fixture and operation | Before | After |
| --- | ---: | ---: |
| 100 acceptances, 80 files, fresh Store clone | 5.72 | 4.67 |
| 100 acceptances, 80 files, warm clone | 2.54 | 1.46 |
| 1,200 files, 23.44 MiB, fresh Store clone | 16.47 | 16.55 |
| 1,200 files, receive one changed file | 0.84 | 0.78 |
| 1,200 files, warm clone after receipt | 5.97 | 5.72 |

There were three runs per tree on the archive and two on the larger
project. The larger project's warm clone spent about 4.9 seconds attaching
and verifying the materialized checkout after the receipt optimization.
Its cold measurements were effectively unchanged at this sample size.
The optimization retains small verified frames within the existing
4 MiB cache budget and syncs the directory of reused objects before
committing the received history. New object publication still uses its
own durable write protocol. [Interrupted and tampered receipt regression](../../../python/tests/test_reference_incremental.py)

### Automatic Saves under a build workload

The managed Save qualification fixture edited one file at a time in a
10,000-file, 100 MiB working tree. Two processes repeatedly compiled the
same generated C translation unit with GCC 16.2.1 at `-O2`, outside the
working tree. The controlled run began timing after initialization and
after the native test suite and exchange measurements had finished.
It produced 12 exact expected States, with a 4.51-second median and a
5.18-second p95 under the fixture's nearest-rank rule. The p95 exceeded
the five-second target. An earlier build run that overlapped other test
and pilot work reached a 5.60-second median and a 7.49-second p95.
Those load profiles differ and do not measure an Automatic Save speedup.

The initializer for the full-size fixture also held the host's attachment
lock long enough for separate `init` test subprocesses to hit their
60-second deadline. Reruns without concurrent full-size initialization
passed. The large setup time, checkout materialization time and warm Save
latency are separate measurements. [Automatic Save benchmark fixture](../../../python/tests/native_qualification/managed_save_latency.py)

## Concurrent checkout and reviewer turnover pilot

The attachment lock now covers stage ownership and final placement.
Initial adoption scans, durable object publication, seeded file copying,
and final verification can overlap work in unrelated projects. A private
checkout's reserved marker is in place before any project files are
copied. A regression held seeded copying open, verified that another
Store could initialize an unrelated project, and checked that the stage
itself refused adoption. The existing overlapping-root tests still
require one successful placement. [Adoption tests](../../../python/tests/test_attachment_adoption.py) · [Seeded checkout tests](../../../python/tests/test_managed_checkout.py)

On qualified Linux/Btrfs, a controlled three-second pause in adoption
preparation delayed an unrelated `init` for 3.81 seconds before this
change. The same command completed in 1.33 seconds after it. In a second
paired run with 4,000 distinct files and 62.5 MiB, an unrelated `init`
started when the larger project's first scan reached object publication.
It completed in 36.44 seconds before the change and 1.35 seconds after
it. Both project sizes produced identical snapshots across the two
versions. The native suite was running for part of this pair, so the
reported times are individual contention samples. They measure the small
command's elapsed time and leave Automatic Save latency as a separate
measurement.

Three isolated Stores on one host accepted Friday, Thursday and Wednesday
from one common base. Each used a distinct accepting key. The authority
operator replaced the third reviewer while that Store was disconnected.
The original invitation was refused by the updated peer. The returning
peer verified the membership invitation while keeping its own accepted
record and unsaved work. Its retired reviewer could no longer sign a new
invitation after refresh. The incoming reviewer reissued the historical
record with current authority. All three Stores then knew all three
heads. A fresh agent prepared the Friday selection. Independent approval,
acceptance, receipt replay and a fresh recipient verified Friday and all
three disjoint station checks. Original working files were byte-identical.
[Reviewer replacement guide](../CLI_WORKFLOWS.md#replace-an-accepting-reviewer)

The blind inbox operator distinguished the unsigned handoff that needed
preparing again from the published revision blocked on reconciliation.
Both previews remained available for inspection. Six independent
low-reasoning agent sessions across the team and recovery exercises
used the CLI, the guides and ordinary handoff materials. Relative,
traversing, and out-of-scope state paths still caused retries. The guide
now states the supported canonical state path more directly.
[Inbox guide](../CLI_WORKFLOWS.md#resume-signing-and-review-with-the-inbox)

### Restore interruption during a backup outage

A restore process was killed after its first file move. The fixture then
wrote two later private edits and left the newer archive destination
disconnected. A fresh agent used the original confirmation to recheck
the interrupted restore. The application paused. An exact keep-current
preview and confirmation completed recovery as private Save 3. Every
working file matched its pre-recovery checksum. `backup status` reported
the pending backup for Save 2 and the last verified archive covering
Save 1. A separate agent recovered Save 1 into fresh local state using
its pins and offline recovery key. The original checkout retained both
later edits. [Recovery guide](../CLI_WORKFLOWS.md#check-a-backup-or-an-interrupted-restore)

### Shift handoff with a full backup destination

The harbor dispatch fixture started with 37 reviewed acceptances, 45
shared files and separate Stores and signing identities for the
contributors and reviewers. Fresh participants received their role, the
public guides and ordinary invitations or handoffs. A first-time dock
coordinator used the foreground watcher and recovered their place after
stopping and restarting it. A later participant worked through a blocked
scan caused by a named pipe. The prior durable Save remained readable
while the second edit was on disk, and the watcher captured the edit after
the pipe was removed. Both runs used automatic Saves for their edits.

The first dock proposal was signed against an older accepted record and
review refused it. A successor used the current invitation to carry only
`dock.md` forward, prepared a new handoff, and left the old checkout and
private note byte-identical. The signing desk published the new proposal
and the lead accepted it. The CLI now points stale proposal reviews to
that carry workflow.

The stock coordinator's archive covered Save 1 at the start of the
outage. An unavailable destination left a request Prepared at Save 2
while work continued through Save 12. The same retry then hit real
`ENOSPC` on a 96 KiB temporary filesystem inside a disposable mount
namespace. No partial archive was published and status still showed
coverage through Save 1. Restoring the destination and replaying the exact
request verified coverage through Save 2. A new request covered Save 12.
The operator used independently pinned recovery material to recover
each Save with fresh state. A fresh participant matched the resulting
checkouts to the receipts and verified when the temperature-logger
instruction appeared. The archive excluded the later unsaved note.

The original lead's signing agent was stopped after the turnover
invitation. The relief reviewer used its trust file, found the departed
publisher's retained amber-label proposal in the inbox, and identified the
exact signed catch-up needed before reviewing the stock proposal. The
operator signed using the relief key. Acceptance kept white labels,
retained the dock change and included only the requested inventory patch.
The earlier proposal stayed inspectable and the reviewer's note remained
byte-identical. The last invitation used the relief reviewer's key.

A fresh recipient used the built wheel, its own Store and the public
guide at 80 columns with color disabled. The pinned clone verified Dock 4,
white labels and the exact inventory line. Only the accepted files
arrived. The recipient made a private Save containing a new note, then
previewed a return to the original Save and left the restore unapplied.
The recipient needed no command retries.

### Clean guest, remote peer and long private history

The December 6 qualification started after the host had upgraded to
CPython 3.14.10 and SQLite 3.54.1. Native commands still require the
previously admitted runtime. We verified and extracted the matching signed
packages into an isolated fixture. Separate QEMU/KVM guests used Linux
7.3.6-11, CPython 3.14.8, the admitted SQLite 3.54.0 hashes, private Btrfs
disks with `/home` mounted `noatime`, and tmpfs at `/tmp`.

The newcomer installed an offline wheel, ran `doctor`, and recorded a
first durable private Save. The minimal guest omitted `/dev/shm` and the
signing library. The first Automatic Save and signed clone attempts exposed
those dependencies. `doctor` now reports both before those workflows run.
After provisioning the dependencies, a real reboot kept the project,
private history and exact working bytes. The newcomer used the documented
rebind preview and confirmation, restarted the foreground watcher and
verified its first new Save against the expected diff. The minimal guest
used the foreground supervisor.

The independently provisioned peer received two signed invitations over
certificate-verified HTTPS, with the offer and trust files delivered
separately. The fixture targeted about 2 MiB/s for large response bodies
and inserted a 25 ms response delay. It closed the second new-object
response partway through receipt. The peer followed the retry instruction
with the same URL, trust reference and CA. The earlier verified object was
requested once. The interrupted object was requested twice. `catch-up`
showed which record was available for review, while a separate clone showed
Dock 7 and a new 1.5 MiB binary asset. All 27 original working-file hashes
matched, including its unsaved private note. The checkout received only
the accepted files. The sender's private path and contents were absent
from both invitation artifacts.

On the host, two warm clone samples per revision were run in before, after,
after, before order for the 1,200-file, 23.44 MiB project. The attachment
proof now computes the exact State directly from the two native passes.
Both passes, the binding recheck, permission and native identity checks,
and final synchronization still run. Comparing the computed State with
the already verified source State needs no second copy of the observed
tree in a spool.

| Warm checkout phase | Previous process CPU median | Updated process CPU median |
| --- | ---: | ---: |
| Verify materialized seed | 6.29 s | 3.94 s |
| Entire attachment | 10.87 s | 8.12 s |

The four warm runs matched the same State and every independently checked
file. The separate mixed-asset fixture also produced identical States and
matched the source binary. Host load varied substantially during the cold
and warm comparisons. These measurements show reduced CPU work on the
attachment path. A stable end-to-end elapsed-time gain remains unverified.

A disposable source had 1,000 linear Git commits dated February through
July 2025. Independent Git-object checks verified all 1,000 file trees.
The same edits were replayed as 1,000 private Yeokcham Saves.
The small fixture included additions, deletions, renames, binary changes,
an executable, a symlink and private content. Store allocation grew from
1.15 MiB at Save 0 to 17.34 MiB at Save 999. The completed archive occupied
17.66 MiB and verified 3,986 objects. Local backup status identified the
exact manifest covering Saves 0, 99, 499 and 999, and showed that the later
Save 1000 lay beyond that archive.

On another disposable guest disk, reserving space lowered the available
bytes reported by `backup status --storage` from about 1.75 GiB to 62 MiB.
Releasing the reservation restored the reported free space. The checked
Save kept its exact State throughout.

A fresh guest received the encrypted archive and separately delivered
pins with no access to the source Store. The CLI refused a missing offline
key, a wrong manifest and a request for the unarchived Save 1000. The
first whole-history install exceeded the ten-minute probe deadline. The
installer now reuses canonical object files already synced into the
private staging Store. Save request keys, ancestry, per-Save verification
and the final verification before publishing the Store remain in place.
The updated whole-history install completed in 351 seconds in another
fresh guest. All 1,000 reconstructed Save references matched the source
list exactly. Separate attachments of Saves 0, 99, 499 and 999 matched
their independent Git manifests, including binary bytes, link targets and
executable bits. The note saved after the archive was absent.
An independent reader distinguished the original Saves from the local
Save 0 of each restored checkout, checked an early-to-late route change,
and identified the excluded Save from the archive receipt. The local
lookup now reports an absent Save separately from a mismatched State.

## Live status, interrupted recovery and forward correction

Four alternating samples per version compared the same working tree and
private State on the qualified host. Live `status` still scans the tree and
rechecks the native binding. It now computes the comparison without writing
the observed objects to a temporary spool. Working `diff` retains the frames
for displaying changes. `status --recorded` explicitly leaves the files
unchecked.

| Live comparison fixture | Baseline median elapsed | Updated median elapsed |
| --- | ---: | ---: |
| Warm 27-file, 1.50 MiB collaboration checkout | 5.91 s | 3.06 s |
| Warm 10,000-file, 100 MiB private checkout | 7.83 s | 6.49 s |

Host load varied during these runs. Process CPU medians also fell from
5.82 to 2.99 seconds and from 7.71 to 6.25 seconds respectively. All
samples reported clean working files at the same fixture-specific State.
These timings measure foreground `status`. Automatic Save latency has a
separate qualification.

A cold guest clone used one TLS connection for all 107 requests. Its
baseline took 17.57 seconds and opened a connection for every request.
The updated clone took 14.80 seconds on the same 98-file invitation. Receipt
of the next invitation fell from 6.36 to 5.11 seconds in the paired run.
Warm checkout took about 25 seconds in each version. In the interrupted
trial, the retry fetched the partial object again and reused the completed
object. A blind recipient verified a change from Dock 2 to Dock 7 and kept
an unsaved reminder in the original checkout. A fresh reader distinguished
the checkout and publication base from the older local review selection using
the updated `status` and confirmed the target with the `catch-up` preview.
[Transfer test](../../../python/tests/test_reference_peer.py)

The guest installing the 1,000-Save archive lost power after reporting
request 500. After a new kernel boot, repeating the same command reused
504 staged requests and completed verification in 200 seconds. All 1,000
original Save references matched, and four milestone checkouts matched their
independent Git manifests. While that installation was still in progress,
a separate local state recovered Save 499 in 9 seconds and verified its
checkout in 12 seconds total. A blind backup operator also recovered an
exact private Save in a fresh Store and verified that the unsaved note stayed
in the original checkout. Backup commands now accept an OpenSSH `.pub` file
directly as the trusted receipt key.
[Recovery workflow](../CLI_WORKFLOWS.md#recover-on-a-fresh-device) ·
[Interrupted recovery test](../../../python/tests/test_cli_backup.py)

The enabled systemd user unit started after two real kernel reboots in a
separate qualified guest. On the first boot it verified the original volume
and workspace and captured the exact offline edit as Save 1. The second
reboot and a same-boot service restart kept the same Save history. The guest
started a delegated systemd user manager as a boot service. A desktop login
session still needs an independent pilot.
[Rebind tests](../../../python/tests/test_managed_rebind.py)

The forward-correction trial opened the verified accepted records before
the mistake, after the mistake, and after a teammate's follow-up. `carry`
merged a disjoint edit on the same file and stopped for an overlapping
delivery edit. A fresh reviewed publication corrected the files. A new
clone verified the corrected content and the original published patch, and
the original acceptance and review proofs remained byte-identical.
A blind drafter prepared the correction for the signing operator. The final
recipient saw the restored opening, the teammate's ending and handoff,
and the corrected delivery time with the warehouse confirmation retained.
The drafter initially supplied an exact Save reference to `share`. The
command now accepts that reference, and an independent replay with the
same request key returned the same publication reference byte for byte.
[Correction workflow](../CLI_WORKFLOWS.md#correct-an-accepted-change) ·
[Correction test](../../../python/tests/test_team_correction.py)

## Warm checkout, Save discovery and a shift handoff

The warm-checkout profile found repeated Python rolling-hash work encoding
the same large file during seeded attachment. The installer now derives
known content identities from the verified source. It reconstructs the
observed State from matching byte digests and keeps both native passes,
binding checks and syncs. The crash regression interrupted publication,
changed an installed file without changing its length, and verified that
retry refused the changed bytes. Restoring the exact bytes let retry finish.
Canonical chunk boundaries were also checked across different input feed
sizes after reducing the rolling-hash work before a cut is eligible.
[Attachment regression](../../../python/tests/test_managed_checkout.py) ·
[Content vectors](../../../python/tests/test_core.py)

| Same 100-file mixed-binary fixture | Baseline median elapsed | Updated median elapsed |
| --- | ---: | ---: |
| Warm HTTPS clone | 19.31 s | 8.62 s |
| Local accepted checkout | 14.54 s | 6.45 s |
| Private attach | 18.06 s | 7.59 s |
| Clean live status | 4.02 s | 3.53 s |
| Clean working diff | 4.72 s | 3.69 s |

There were two alternating samples per version. Each materialized checkout
matched the same State and an independent byte, type and mode comparison.
The maximum-size inline-file `status` fixture varied in unpinned runs. Four
alternating samples per version pinned to the same CPU verified the same
10,000-file, 100 MiB State. Median elapsed time fell from 3.28 to 2.84 seconds
and median process CPU time from 3.26 to 2.82 seconds. These checks measure
foreground inspection, with no durable Save being written.

The 10,000-file, 100 MiB Automatic Save fixture verified all 12 durable
States when run during the full native suite. The measured p95 was 28.34
seconds, above the five-second reference target. This run records contention
on the test host. A paired baseline under identical load was unavailable.
Separate runs without the test suite also missed the target. The previous
revision measured a 4.04-second median and 10.88-second p95. The updated
revision measured an 8.45-second median and 9.39-second p95. Each run verified
the same 12 exact States. These were sequential runs with variable host load,
so they leave the cause of the different medians open.

A fresh contributor began with a path and a clue across 278 private Saves.
The first path-history page had no matches. The printed `--before` led to
the older change, and the contributor inspected it, labeled the exact Save
and carried only the loading checklist edit onto the approved Dock 7 plan.
Three later read-only repetitions checked both pages across all 278 Saves
in a median 3.12 seconds, including two CLI invocations.
The HTTPS fixture added 60 ms per request and interrupted an object body.
The retry downloaded nine verified objects and reused 29. A second fresh
contributor prepared a disjoint route change while retaining a private note
in the earlier checkout. [Save discovery](../CLI_WORKFLOWS.md#find-a-private-save-by-path-or-label)

The operator signed the two exact handoffs with distinct publisher keys and
accepted them together using an independent reviewer. A later proposal from
the departing publisher was refused after a membership update, and a new
publication under that key was refused after their local Store received the
update. Their private edit stayed in the original Store. The incoming shift
opened the verified plan after an interrupted transfer, with 17 objects
downloaded and 29 reused. The recipient identified the older review selection
and the record available for catch-up, and verified that the stale offer was
absent from the inbox. Their earlier unsaved reminder stayed private.

The archive inventory starts with receipt, manifest and metadata checks
and lists original Save references without installing a Store. The first
page of the 1,000-Save archive took a median 0.98 seconds over five runs.
A fresh recovery operator first verified that a missing recovery key failed
without producing local state. After the key became available they recovered
the exact Gate B and Gate C drafts from two Spaces into separate checkouts.
The archived original desk was at Gate A after an actual restore. The
inventory explained the nonlinear cursor and the need for an independently
pinned shared checkpoint. Selective recovery verified the file data it used.
[Recovery workflow](../CLI_WORKFLOWS.md#recover-on-a-fresh-device) ·
[Archive inventory test](../../../python/tests/test_backup_inventory.py)

An independently provisioned KVM guest exercised real PAM and systemd-logind
TTY login, logout, and relogin. The edit made with the user manager stopped
became Save 2 when the service started on the next login. QEMU and the guest
kernel recorded deep ACPI S3 entry and exit, with a 5.062-second difference
between the guest's boottime and monotonic clocks. Automatic Saves logged wake
reconciliation, kept Save 2, and captured the next edit as Save 3. All four
Saves were opened and byte-compared. A graphical login session and physical
laptop suspend remain unqualified.

## Replacement workstation and private device exchange

A fresh recovery operator received an encrypted archive, a signed checkpoint
and separate pins. Two Spaces and all six original Save references were
available after whole-history recovery. The operator opened the two Saves
that were current at backup, including desk Save 0 after a completed restore
with later Saves still present. They opened the earlier Gate B draft separately
and saved the next desk edit from Gate A. The one retry was an inspection from
a directory outside an attached Space. The guide now identifies where to run
that inspection. A clean Btrfs guest installed the wheel offline and repeated
the recovery and continuation. A native regression kills installation after
the staged metadata commits, then checks that retry preserves the exact
parents and cursors without importing the old native bindings.
[Recovery workflow](../CLI_WORKFLOWS.md#recover-on-a-fresh-device) ·
[Interruption regression](../../../python/tests/test_backup_inventory.py)

A fresh user exchanged two divergent private Saves between separate local
Stores with disposable signing identities. Each side opened the other's
exact Save in a different directory and saved a continuation. The source
files, later unsaved notes and both original cursors matched their pre-transfer
copies. Replay returned the same local reference, and wrong sender and
manifest pins were refused. The initial quickstart link led to team setup.
It now links to owner-only exchange. This exercise used local artifacts and
separate Stores for the two devices and delivery channels.
[Private exchange guide](../CLI_WORKFLOWS.md#continue-private-work-across-two-offline-devices)

A second fresh user installed the pinned runtime offline alongside system
CPython 3.14.10 and SQLite 3.54.1. The user-local virtual environment ran the
admitted CPython 3.14.8 and SQLite 3.54.0 and captured a verified Automatic Save
in the foreground. A separate systemd guest kept its Btrfs home after the two
system packages were replaced in its root image. The existing login service
resumed after PAM login and produced the next Save. A further clean reboot
and login produced another Save. The package test used a disposable guest
root and covered Python and SQLite replacement.
[User-local installation](../../INSTALL.md#install-alongside-system-python-and-sqlite)

With two large captures and two compiler jobs running, three exact rounds
verified that the small edited Space could use the additional bounded
worker slot. Foreground inspection tests also measured fresh-process CLI
startup, live comparisons and attachment. Recorded inspection still missed
the interactive budget in the measured samples. A fresh user independently
identified the recorded Save and unsaved draft in each Space, verified the
new Automatic Save, and compared all sibling working-file hashes before and
after. The trial found that `space-list` wrapped raw rows and lacked checkout
paths. The human view now prints exact IDs, recorded paths and Save numbers.
[Foreground and shared-Store qualification](V2_FOREGROUND_AND_SHARED_STORE_QUALIFICATION.md)

## Long-history backup, scoped restore and proposal resolution

A disposable project used 4,102 synthetic Git commits to seed 4,102 exact
Yeokcham Saves with the normal Save request constraints. The final two
Saves contained distinct 68 MiB binary assets. `backup plan` reported
4,102 Saves without a recorded verified backup, 14,347 unique objects and
143,983,462 canonical object bytes. Its closure check took 35.90 seconds.
The test killed the backup process after it staged 1,024 encrypted blobs.
The requested destination was still absent and `backup status` reported
Prepared. Repeating the same request reused all 1,024 blobs. The resumed
create took 156.07 seconds and verified a receipt covering every Save.
The fresh recovery operator's whole-history install took 4 minutes 27.252
seconds. An independent check compared all 4,102 original Save references,
parent links and the current Save in the recovered Store. The operator
opened the first plan and the two binary editions in separate checkouts,
then recorded a new private Save from the current plan. Both artwork hashes
matched the corresponding Git blobs, and the source-only unsaved note was
absent. The operator completed the workflow without a command retry. A separate
selective recovery of Save 0 took 1.166 seconds before checkout, and the
opened plan matched the earliest Git commit byte for byte. Segmented
recovery now reports staged and reused object counts during installation.
[Backup workflow](../CLI_WORKFLOWS.md#encrypted-backup-and-recovery) ·
[Backup interruption and replay tests](../../../python/tests/test_cli_backup.py)

A fresh user restored a deleted checklist while keeping two unsaved edits
to a different file. Writing a second notes edit after preview caused the
first confirmation to refuse. A new preview and confirmation restored the
checklist byte for byte. Repeating the confirmation preserved both file
contents, inodes, sizes and modification times. Recorded status marked the
files unchecked and live status identified the remaining unsaved work.
[Scoped restore workflow](../CLI_WORKFLOWS.md#local-history-and-handoff)

A second fresh user set up two publishers and two reviewer identities. Both
publishers proposed a delivery day and a separate independent file. The user
prepared a resolution selecting Friday, obtained independent approval of the
exact proposal and opened its accepted record in a fresh Store. Byte checks
verified both independent files and the Friday schedule. The unresolved
preview exited 1, which stopped the user's strict shell script. The guide
now states that exit status, and the preview points directly to `--choose`.
[Resolution workflow](../CLI_WORKFLOWS.md#resolve-conflicts-between-signed-proposals)

The paired CLI startup runs verified identical JSON and reduced the median
for `status --recorded` on both the one-file and 10,000-file fixtures. The
fresh-process p95 remains above the interactive target.
[CLI startup measurements](V2_CLI_READ_STARTUP_QUALIFICATION.md)

## Checkout updates, membership receipts and incremental recovery

A new participant received signed Friday and Monday invitations in an
existing Tuesday checkout. Both receipts left Tuesday's working files in
place. The participant previewed and applied the exact Friday record in the
same directory. The preview added the loading checklist, changed delivery
to Friday and removed the old map. Save 0 still contained Tuesday's map.
The original confirmation replay returned the same Save. A second checkout
with overlapping private edits refused the update. The participant opened
Monday separately and verified all original working-file hashes. The native
test also kills the process after one file move, resumes the journal, and
exercises recovery when another edit arrives after the interruption.
A fresh repeat discarded the first confirmation response. The CLI reported
that the update was already applied, and the two history receipts matched
byte for byte. The original Friday files opened from Save 0 in a separate
checkout, and all 37 input exchange files matched their original checksums.
[Checkout workflow](../CLI_WORKFLOWS.md#bring-a-checkout-forward) ·
[Native update test](../../../python/tests/test_checkout_update.py)

An independent publisher missed two membership updates. The operator's
receipt list stayed unchanged after the publisher received the latest
invitation and issued an acknowledgment. Recording the signed receipt
confirmed that publisher for the exact epoch and policy. Replaying delivery
and recording left the receipt list byte-identical. The original private
Save and unsaved edits also matched. The CLI refused acknowledgment before
receipt and after trying to acknowledge the skipped policy.
[Membership workflow](../CLI_WORKFLOWS.md#confirm-receipt-of-a-membership-update) ·
[Membership receipt test](../../../python/tests/test_membership_receipt.py)

For a project with an 88 MiB binary, a full archive was verified, then one
line was appended to a text file and saved. The incremental archive reused
1,315 objects and wrote 65 new objects. Both timed operations covered the
same two Saves. The incremental request ran first. The full backup also
includes metadata for that preceding request. Both times include reading
the archive back and verifying the retained contents.

| Second backup | Elapsed | Encrypted blob bytes written |
| --- | ---: | ---: |
| Full | 73.364 s | 95,058,226 |
| Incremental | 53.405 s | 2,179,809 |

A fresh recovery user had only the latest archive at first. The CLI named
the required base manifest and instructed the user to supply `--base`.
With the full archive available, recovery returned both original Save
references. Both opened checkouts matched the independent binary checksum.
The first attach exposed the requirement for a separate workspace parent.
The updated recovery guide gives a directory layout and calls out the base
option next to the recovery command. A fresh offline Btrfs guest installed
the wheel and repeated the recovery and content checks.
The 88 MiB fixture also restored both exact Save references and the current
cursor. The attached checkout matched the independent binary checksum and
the new checklist. With the native suite running, whole-history recovery
took 348.489 s and attachment took 80.859 s.
[Incremental backup workflow](../CLI_WORKFLOWS.md#back-up-changes-against-a-verified-full-archive) ·
[Backup recovery test](../../../python/tests/test_cli_backup.py)

Another participant recovered the archive and made an unsaved edit. Live
status detected it, recorded status marked the working files unchecked,
and the working diff showed the exact extra line. Warm recorded status p95
on the 10,000-file fixture was 49 ms. A fresh process took 646 ms p95. With
the integrated runtime code and no concurrent test suite, the 100 MiB
Automatic Save fixture verified 12 exact States at 1.59 s p95.
[Inspection measurements](V2_CLI_READ_STARTUP_QUALIFICATION.md) ·
[Automatic Save fixture](../../../python/tests/native_qualification/managed_save_latency.py)

The runtime candidate `9beb79d` used CPython 3.14.8, SQLite 3.54.0 and
local `noatime` Btrfs. The first native run found a collaboration test
expecting the older clone hint. The corrected test checks the separate
checkout guidance for dirty workspaces. The full rerun at `453540f` passed
1,486 tests with seven fork deprecation warnings. The host skipped the
trusted system binary test because its runtime was in a user-owned directory.
That test passed with the guest's root-owned system binaries. All 376 portable
tests passed, along with lint, strict mypy, documentation and workflow checks,
and the wheel build.

## Returning to work and maintaining a long-lived Store

A fresh contributor cloned a pinned Friday version, edited the delivery file
and added a private checklist line. Receiving the Monday invitation left the
files and review selection alone. Recorded status left the files unchecked,
and live status identified the two unsaved edits. The in-place preview flagged
delivery as the only conflict. The contributor selected the team's delivery
and kept the checklist line. Applying the preview recorded a safety Save and a
new current Save against Monday. Replay kept both file hashes and history
identical. The native test also merged edits to separate lines of one file,
refused confirmation after a further edit, and resumed after a process kill
during native file moves.
[Checkout workflow](../CLI_WORKFLOWS.md#bring-a-checkout-forward) ·
[Update regression](../../../python/tests/test_checkout_update.py)

On a fresh Store, one user recovered the archived current Save with independent
pins. A missing full base produced its exact manifest and recovery option.
After supplying the base, the checkout matched the original State and the
independent binary checksum. The user made a further private Save. Follow-up
checks verified that repeating recovery identifies the existing checkout and
leaves that later Save intact. Inventory now repeats the required base option
where it suggests the recovery command.
[Recovery workflow](../CLI_WORKFLOWS.md#recover-on-a-fresh-device)

The qualified runtime exercised the same encrypted archives before and after
the changes. The 88 MiB runs were individual samples under varying workstation
load. The 8 MiB runs used the same two CPUs and similar starting load. Binary
checksums matched throughout, and both whole-history runs returned the original
Save references, history and cursor. The candidate proves the archive's closure,
stages immutable frames, and verifies the installed addresses and metadata.

| Recovery operation | Baseline elapsed | Candidate elapsed |
| --- | ---: | ---: |
| Install 88 MiB whole history | 171.22 s | 29.64 s |
| Install 88 MiB history and attach current Save | 281.79 s | 105.93 s |
| Open 88 MiB current Save via selective recovery | 237.63 s | 87.47 s |
| Open 8 MiB current Save via selective recovery | 16.10 s | 8.48 s |

The baseline selective route used inventory, exact Save recovery and attach.
The candidate uses `backup recover --current`. These wall times describe the
test fixture and workload. The tested byte and identity checks are independent
of timing. [Archive recovery tests](../../../python/tests/test_backup_inventory.py)

In a Store with 4,097 Saves, repeated fresh status, history and live diff
commands matched the earlier JSON and terminal output. Status and history
reused their ownership-checked metadata image. A new image after live scanning
still checks for concurrent changes. The shell median improvements were modest
under compiler activity and a separate Automatic Save workload. The integrated
100 MiB reference run verified all 12 Automatic Save States at 1.90 s p95.
[Inspection timings](V2_CLI_READ_STARTUP_QUALIFICATION.md) ·
[Automatic Save fixture](../../../python/tests/native_qualification/managed_save_latency.py)

A fresh operator inspected an older Store, tracked three verified manifests,
and found the incremental archive's exact base. Retirement refused while the
base was still needed. The operator retired the incremental first, then the
base. The replacement still covered both original Saves and opened the exact
current checkout in a fresh Store. All 165 supplied archive file paths and
digests stayed identical. The operator quarantined and purged one proven
unrooted object. The report stated its logical size and the original checkout
remained clean. The refusal now distinguishes a verified dependent archive
from a backup request that still needs to finish.
On the 4,102-Save Store, the metadata-only report took 1.108 s and listed all
Saves as covered by active receipts. The optional verified closure scan took
38.7 s during the native suite and found no cleanup candidates. A separate
Btrfs guest test reached 11,042,816 available bytes, refused quarantine of a
retained State, and reclaimed 24 orphan objects totaling 1,574,400 logical
bytes. After removing the test disk reservation, the next edit became Save 1.
A fresh offline wheel installed the current backup into another checkout,
verified the binary hash and preserved the next private Save across replay.
[Storage workflow](../CLI_WORKFLOWS.md#check-capacity-and-rotate-a-backup) ·
[Storage regression tests](../../../python/tests/test_cli_storage.py)

The final native suite at `ecbee94` passed 1,490 tests with seven fork
deprecation warnings. The host skipped the trusted system binary hash test.
The test passed in the guest with its root-owned runtime binaries. All 376
portable tests passed after correcting compatibility with an older preview
payload. Ruff, strict mypy, documentation and workflow checks, the wheel build,
and the offline wheel installation passed.

## Large handoffs, archive boundaries, and a replacement review shift

The exact Save handoff used an 88 MiB binary generated from a fixed seed, an
executable, a symlink, and an empty directory. A fresh checkout of the same
Save on the qualified runtime took 100.73 seconds on `ee5fb3b` and 25.12
seconds with per-attachment chunk-boundary reuse. Each run used CPU 5 and a
separate destination in the same Store. The paired CPU profiles recorded four
canonical chunk walks before the change and one afterward. Each retained
closure still checks the current object addresses and full file digests.
Independent comparisons matched the binary bytes, symlink target, executable
mode and empty directory. These were individual measurements on a shared
host, with varying background load. [Closure and interruption regressions](../../../python/tests/test_core.py)
· [Exact handoff regression](../../../python/tests/test_contextual_cli.py)

A fresh successor opened the large Save in 20.37 seconds, wrote a private
handoff, and verified the exact new reference and its diff. The original
remained at Save #0. The successor's explicit Save took 50.75 seconds, and the
exact historical diff took more than 40 seconds. The attach change adds
optional phase messages. Manual Save and historical diff still have distinct
large-file costs. [Handoff workflow](../QUICKSTART.md#use-yeokcham-v2-locally)

A baseline lost-Store drill found that two authorized reviewers could accept
the same proposal independently if the replacement signed before learning
about the newer shared decision. The two accepted records had equal State IDs,
and receipt exposed two heads. Whole-history recovery reinstated the archived
accepted history. An outstanding candidate needed its original signed offer,
and its earlier local approval was absent. In the updated CLI a fresh reviewer
matched the archived checkpoint, received the separately pinned newer
invitation and found the exact newer accepting record using ordinary
`preview`. The reviewer left that revision out of the next signing selection
and kept the recovered private checkout unchanged.
[Replacement-device workflow](../CLI_WORKFLOWS.md#resume-team-review-on-a-replacement-device)
· [Reviewer recovery regression](../../../python/tests/test_backup_inventory.py)

In the archive-boundary fixture, 16,384 retained Saves alternated two
immutable file States. A verified full archive covered every Save. One
more local Save succeeded while both full and incremental archive
creation refused. A fresh archive operator diagnosed the one uncovered Save
with the destination disconnected. After reconnection, fresh checkouts
verified the earliest and latest protected versions byte-for-byte.
An independently keyed owner-only transfer verified the uncovered Save's
original reference and opened its exact files in a different Store. A
separate binary-churn drill
changed a 384 KiB asset on each of ten Saves. Five Saves accumulated while
the archive destination was disconnected. The new incremental archive
verified after reconnection, and separate fresh checkouts matched the
recorded checksums for the earliest and latest versions. A reduced-budget
regression exercised a one-byte-over refusal using real canonical frames.
Another regression confirmed that the whole-history request limit still allows
`backup recover --current` to open the exact archived Save. The native 4 GiB
canonical-byte boundary was not exercised at full size.
[Archive limits and workflow](../CLI_WORKFLOWS.md#encrypted-backup-and-recovery)
· [Archive regressions](../../../python/tests/test_cli_backup.py)

In the next shift, a separate contributor opened the current invitation with
fresh state. The simulated build wrote 163 ignored files without adding any
private Saves. During the 46.7-second watcher outage, live status showed an
unsaved dock edit and identified the previous automatic check. The restarted
watcher reported Ready in 1.36 seconds, and live status confirmed the new
exact Save within 2.18 seconds of restart. Both foreground exits left the
supervisor lock available. The operator then changed the reviewer, verified
that the updated reviewer refused the old-epoch offer, and published only
`dock.txt` from the same private Save under the new authority. Acceptance
replayed with the same record and State. A fresh recipient verified both
delivered files and found no private notes or build output. All pilot roles
used disposable Stores and signing keys. The trial compressed handoffs on one
Linux machine. A human newcomer run and sustained physical-laptop use remain
open. [Automatic Save and ignore guide](../QUICKSTART.md#use-yeokcham-v2-locally)
· [Reviewer turnover](../CLI_WORKFLOWS.md#replace-an-accepting-reviewer)

The separate 100 MiB reference workload ran with CPython 3.14.8 and SQLite
3.54.0 on CPU 3 while the native suite ran on other CPUs. All twelve
Automatic Saves matched independently computed State IDs. The measured
p95 was 2.58 seconds against the five-second target.
[Reference metric and procedure](../V2_DEFINITION_OF_DONE.md)

The native suite at `224f306` passed 1,494 tests with seven fork deprecation
warnings. The trusted runtime hash case skipped on the host and passed in
the offline Btrfs guest. The same guest installed the wheel, recovered the
exact current archived Save, and verified that replay preserved the next
local Save. All 378 portable tests passed, along with lint, formatting,
strict typing, workflow and documentation checks.

## Routine Saves, archive rollover, and a Git trial

The qualified runtime profiled explicit `save` and exact historical `diff`
with a small text edit beside an unchanged 88 MiB binary. The original
and candidate runs used CPU 5 on the same host. These were individual
profiled runs under varying background load. The explicit Save used the
chunk-boundary proof from the current native scan. Historical diff reused
proved boundaries across its two snapshots. Both operations continued to
read and verify retained object addresses and full content identities.
Measured chunk walks fell from two to one for each command. The old and new
historical diff JSON matched byte-for-byte. Removing or corrupting a retained
chunk refused historical diff, and corrupted content prevented a durable
manual Save receipt. [Save and diff regression](../../../python/tests/test_contextual_cli.py)

| Operation | Baseline at `770f651` | Candidate |
| --- | ---: | ---: |
| Explicit Save after a text edit | 45.01 s | 27.02 s |
| Historical diff of the two exact Saves | 44.46 s | 22.76 s |

A follow-up pair replaced an 8 MiB binary on the same pinned CPU with the
suite and archive jobs idle. Save took 5.47 s before and 3.46 s after.
Historical diff took 8.56 s before and 4.49 s after. Both States and the
rendered changes matched. An earlier pair alongside the suite and archive
jobs had slower candidate wall times. The quiet pair is one sample per
revision. A separate 2,400-file fixture also produced matching States and
changes.

The 100 MiB, 10,000-file Automatic Save fixture verified all twelve
expected States in each run. With the suite and archive staging idle,
median latency was 1.67 s and p95 was 1.81 s. With both jobs active on the
same host, median latency was 3.40 s and p95 was 6.58 s. The five-second
target passed in the quiet run and remains open under competing load.

The archive byte fixture generated real canonical frames on demand for 44
snapshots. The production walker accepted 4,294,967,295 and 4,294,967,296
unique bytes and refused 4,294,967,297. An independent hash check covered
every accepted frame and the final over-limit frame. The public CLI also
verified an encrypted full archive with 4,290,766,080 canonical bytes across
44 Saves. Creation and verification took 1,016 seconds on the shared
Btrfs host. All 65,520 ciphertext files matched their independent SHA-256
names. The earliest and latest Saves recovered in fresh state and matched
their expected file digests. Adding Save #44 took the retained closure
over the actual byte cap. Both full-history planning and incremental
creation refused the request and left Save #43 covered. With the full
archive disconnected, the standalone range for #44 selected 5,908,114
canonical bytes. Creation and verification took 1.26 seconds. Fresh
recovery took 1.96 seconds and matched the exact Save and every file digest.
Each endpoint retained its own verified receipt.

The rollover CLI regression also killed the archive writer while staging a range.
Retrying reused the frozen selection even after another Save and
refused changing the bounds under the original request key. The old and
new archives recovered exact Saves independently.
An independent operator created a verified range for Saves #16384–#16385
after locating the former full archive's last receipt at #16383. A fresh
Store opened #16385 with older archive reads blocked. The old archive's
file hashes matched, and the new checkout matched the archived State and
exact file bytes.
[Standalone ranges](../CLI_WORKFLOWS.md#continue-backing-up-with-standalone-save-ranges)
· [Interruption regression](../../../python/tests/test_cli_backup.py)

A fresh Git user captured a selected Python edit from a pinned commit
in a side-by-side trial. The user published and accepted that path with
independent publisher and reviewer Stores and keys. The user's return patch
was staged in an independent Git clone and passed two project tests and a
focused regression assertion. A complete source fingerprint matched after
the trial, including the source branch, HEAD, index, staged and unstaged
diffs, project files, and untracked draft. The guide now connects the
pinned Git baseline, accepted team baseline, and publisher checkout. A
baseline trial also found that Git export attributes can omit or substitute
tracked files, so the guide materializes the pinned commit with a temporary
index. [Side-by-side Git trial](../CLI_WORKFLOWS.md#try-yeokcham-on-an-existing-git-project)
· [Git round-trip regression](../../../python/tests/test_git_handoff_baseline.py)

A newcomer and a separate successor used the CLI at 80 columns with color
disabled. The first recorded a private gate edit and safely previewed a
restore. The second opened the exact Save, added a single manifest
instruction and verified the first checkout's later working diff was
unchanged. A fresh reviewer then received two conflicting proposals from
separate Stores and signing keys. The reviewer independently identified
the requested gate instruction and binary object, accepted the selective
result, and verified it in a fresh trusted clone. The competing proposal
stayed in the inbox and the reviewer's own draft stayed in a private Save.
The feedback led to visible runtime diagnostics in the main
help, a clearer restore help description, and including the custom state
directory in a handoff. Exact identifiers remain copyable on one logical
line. [Quickstart](../QUICKSTART.md)

On an offline Btrfs guest, foreground `service-run` initially refused an
enrolled workspace after a reboot. Context discovery rejected the old
attachment before the worker could check the durable enrollment. With
foreground discovery admitting that recovery case, the worker verified the
same native workspace before capturing. The wheel trial exercised an
emulated CPU pause, an actual guest reboot and a post-reboot edit. The guest
verified all four private Saves and opened the latest from a standalone
encrypted range in a new Store. Ignored build output stayed outside the
recovered checkout. Physical sleep, laptop behavior over a working week,
and a human newcomer session remain to qualify.
[Reboot workflow](../CLI_WORKFLOWS.md#resume-a-workspace-after-reboot)

Native verification at `a9cda91` finished with 1,497 passes and one
trusted-runtime skip. That skipped test passed in the isolated qualified
guest. After the follow-up changes, 48 focused native tests and all 379
portable tests passed. Lint, formatting, strict typing, workflow checks,
documentation links, and the wheel build also passed.

## Busy editing, archive rotation, and a release rehearsal

The release candidate was `4f3b85b3d669422409443b3505f120373ff22124`.
Managed capture reused chunk-boundary proofs from the exact previous
verified contents in that worker. Both native observation passes and the
readback of the retained closure still ran. A corrupted retained chunk left
the previous durable Save current. The archive writer continued to sync
every encrypted file and synchronized the staging names in bounded batches
before linking them. It synchronized those links before publishing the
receipt. The interruption test killed the writer both before the first
link and inside a batch and recovered the same frozen selection on retry.
[Managed capture regression](../../../python/tests/test_managed_capture.py)
· [Archive interruption regression](../../../python/tests/test_cli_backup.py)

With small text edits beside an unchanged 24 MiB binary, median Automatic
Save latency was 9.17 s on the baseline and 0.92 s on the candidate. The
retained-verification phase alone had medians of 8.32 s and 0.11 s. The
three exact States matched on both revisions. Explicit Save and historical
diff still took roughly 11–13 s in this fixture and produced matching States
and change output. Both versions ran on the same pinned core during other
qualification work. An 88 MiB run timed out before its first edit during
cold initialization, so it supplied no timing comparison.

A standalone archive of 2,400 files made 2,408 staging-directory syncs
before batching and 19 after. Each run still made 2,413 file syncs and
returned the same exact Save through verified inventory. In baseline,
candidate, candidate, baseline order the two-sample median for archive
creation and verification was 52.43 s before and 31.84 s after. The native
suite was active on other CPUs during that comparison.

A 100 MiB Automatic Save run with a separate signed archive writer active
measured 4.74 s p95 on the staging-batch implementation. The compiler
run measured 8.81 s p95, and a concurrent two-Space run during a native
suite and benchmark activity measured 31.83 s p95. Every timed receipt
matched its expected State. The different background activity limits
comparisons between revisions. Under contention the five-second target
remains open. The uninstrumented one-Space reference run on the pinned
release started its writes after the suite and other benchmark jobs ended.
All twelve States matched, with a median of 2.04 s and p95 of 2.70 s.

With a reduced Save cap in the native test, full archive creation refused
the retained history. A newer union of three standalone ranges covered the
old receipt across two Spaces. The CLI verified every replacement against
its signed manifest, refused missing exact Saves and active dependent
requests, and accepted the same replacement set in either argument order
on retry. Fresh recovery matched the expected bytes with the old archive
disconnected. Whole-history archives with shared or operation recovery data
still require a whole-history replacement. The new range rotation retains
exact private Save recovery. [Archive rotation workflow](../CLI_WORKFLOWS.md#check-capacity-and-rotate-a-backup)

The bounded HTTPS reader overlapped up to four exact object reads below an
authenticated base URL. The verifier consumed the same frames in the same
order and persisted verified objects before completing receipt. Under a
35 ms server delay per request and a shared 256 KiB/s response-body budget,
the four-transition fixture took 10.455 s median at `fa24f2d` and 5.137 s
at the candidate, with three runs per revision. Both sent 213 requests,
downloaded 204 exact missing objects and reused three local objects. They
transferred 137,302 response payload bytes and verified the same accepted
head. An interrupted or corrupt object refused receipt. Retrying reused
only objects already retained by the verifier. A sparse fixture with 24
transitions and 48 serial control reads took 2.466 s before and 2.674 s
after. Bounded object reads did not improve that workload.
[Remote review workflow](../CLI_WORKFLOWS.md#resume-signing-and-review-with-the-inbox)
· [Transfer regressions](../../../python/tests/test_reference_peer.py)

An accelerated lifecycle used the same offline wheel for three accounts on
a Linux x86-64 guest with local `noatime` Btrfs and its own systemd user
manager. Separate publisher and reviewer keys signed and accepted the
selected gate instruction. The recipient clone contained the accepted file
alone. Re-enabling Automatic Saves from a second virtual environment
switched the active process to that interpreter. Identical enable kept the
same process. Restart captured an edit made while stopped, and a real guest
reboot started the enrolled service and captured the next edit. All five
private Saves passed history verification. A third account rejected the
wrong receipt key and opened the archived current Save using independently
supplied pins. It matched the exact State and private source bytes, with no
generated build output. The run took 103 seconds including guest startup and
shutdown. Physical suspend, interactive login and a first-time human session
still need qualification. [Runtime upgrade workflow](../../INSTALL.md#verify-automatic-saves-after-an-upgrade)

Three fresh packet trials used the pinned wheel and public guides. A newcomer
captured two route edits across a foreground watcher restart, saw generated
writes leave history unchanged, and opened the earlier Save without altering
the current checkout. An archive operator rotated one four-Save archive using
three ranges, then inspected recorded coverage with one replacement missing.
The remaining ranges were readable without the older archive or the missing
replacement. The other Space's exact version was absent from those ranges.
A returning reviewer refused an older trust pin and retried the same latest
invitation over a connection cut twice. The previous selection stayed
current until the reviewer signed catch-up. A separate checkout contained
49 expected Friday files. The Tuesday checkout and private review note
matched their original hashes. The trial feedback added help in the guides
for reading foreground Save events and opening a received record locally.

The full parallel native run on the pinned candidate reported 1,499 passes,
seven skips and one `Busy: process lock deadline` in the periodic-scan
test's polling reader. That test passed in a targeted rerun. The six
Jujutsu cases skipped by the initial tool path passed with Jujutsu 0.46.0.
All three runtime-hash tests passed in the qualified guest, including the
case skipped on the host. Portable tests passed all 379, and lint, strict
typing, workflow checks, documentation links and offline builds passed.

## Coverage matrix

| User activity or condition | Evidence and remaining question |
| --- | --- |
| Install from an offline wheel and initialize an ordinary project | Earlier blind setup installed from a supplied wheel and initialized an existing project. The human newcomer run remains open. [Blind setup trial](V2_AUTOSAVE_AND_CONFLICT_ITERATION.md#follow-up-blind-team-workflow) |
| Install with the wrong interpreter, SQLite build or mount | The native runtime gate checks the supported configuration. macOS, Windows and other filesystems remain outside this release profile. [Install guide](../../INSTALL.md) |
| Start in a populated directory with ignored files, a copied marker or another VCS | The native tests exercise ignore rules and refused attachment placement. Preserving existing V1 history involves a separate migration task. [Ignore tests](../../../python/tests/test_managed_ignore.py) · [Contextual CLI tests](../../../python/tests/test_contextual_cli.py) |
| Edit, add, rename or delete files and inspect a working diff | Earlier CLI and watcher trials exercised live edits, exact Saves, editor-style replacement, and restart after a rename. [Contextual CLI tests](../../../python/tests/test_contextual_cli.py) · [Automatic Save trial](V2_AUTOSAVE_AND_CONFLICT_ITERATION.md#automatic-save-feedback) |
| Work with binary files, executable bits, empty directories or symlinks | The distinct-key trial exercised binary review and exact acceptance. The fresh archive drill reproduced executable bits, empty directories and symlinks. [Recovery drill](V2_TEAM_BOOTSTRAP_QUALIFICATION.md#follow-up-backup-recovery-drill) |
| Watcher starts, stops, blocks, restarts, wakes, or loses event hints | A live systemd trial covered the first four cases. Native tests cover worker death, missed events, overflow and a simulated wake-clock jump. A long-running laptop pilot remains open. [Watcher tests](../../../python/tests/test_managed_service.py) |
| Busy build, scan limits or resource loss | CLI tests verify scan-limit diagnostics and the previous Save. Restore tests exercise storage exhaustion. Earlier two-Space runs passed under compiler load. The newest tests also reproduced missed latency targets under contention, with exact Save receipts. [Busy editing](#busy-editing-archive-rotation-and-a-release-rehearsal) · [Scan tests](../../../python/tests/test_contextual_cli.py) · [Interrupted restore tests](../../../python/tests/test_restore_executor_qualification.py) |
| Preview a restore, keep editing, apply a fresh confirmation or retry a stale one | The CLI regression checks the stale refusal, the new preview and the retained private Save. [Restore CLI tests](../../../python/tests/test_contextual_cli.py) |
| Interrupt restore in Prepared, Applying, Safety or purge | Native process-kill fixtures and guest reboots exercised recovery, containment and replay. A live human recovery drill remains open. [Guest reboot results](V2_TEAM_BOOTSTRAP_QUALIFICATION.md#recovery-across-boots) |
| Restart with a remounted or substituted workspace | Native tests exercise rebind and refusals for mismatched markers or volumes. The recovery run also enrolled an older legitimately pinned workspace. [Rebind tests](../../../python/tests/test_managed_rebind.py) · [Guest reboot results](V2_TEAM_BOOTSTRAP_QUALIFICATION.md#recovery-across-boots) |
| Hand off private work to another local agent or retry after a lost response | Exact references and separate Spaces were exercised after the first sender died. The successor's work and the sender's later work stayed separate. [Handoff CLI tests](../../../python/tests/test_contextual_cli.py) |
| Continue private work across two devices | Local isolated Stores exchanged exact encrypted Saves in both directions, verified origin, replayed receipts and preserved both original checkouts. [Replacement and private-device trial](#replacement-workstation-and-private-device-exchange) |
| Start a team and invite a peer from a populated private project | The CLI trial verified an empty private-to-shared boundary. The two-key setup has crash and concurrent initializer tests. [Setup tests](../../../python/tests/test_team_init.py) |
| Parallel contributors publish disjoint work or competing changes | The one-machine pilot covers competing selections of 3 through 10 distinct publishers, text, binary and directory conflicts, and one accepted selection combining 11 compatible revisions. |
| Share only chosen paths or intentionally remove a path | Prior collaboration and projection tests cover selected paths and explicit deletion. The distinct-key trial kept private notes out of the accepted checkout. [Projection tests](../../../python/tests/test_public_projection.py) |
| Receive the wrong artifact, corrupt material, a stale proof or a duplicate | Unit and integration tests cover pinned receipt, tampering and immutable replay. The distinct-key trial verified wrong revision IDs and attempted authority rollback. [Incremental history tests](../../../python/tests/test_reference_incremental.py) · [Authority tests](../../../python/tests/test_authority_bundle.py) |
| Receive or publish through a remote connection | Loopback and separately provisioned guest trials verified interrupted transfers and object reuse. A delayed, shared-bandwidth fixture confirmed faster object-heavy catch-up after overlapping object reads. Control-heavy history and production wide-area latency remain open. [Remote catch-up](#busy-editing-archive-rotation-and-a-release-rehearsal) |
| Rotate signing roles during offline work | A three-Store pilot exercised independent accepting keys, reviewer replacement with the authority key present, refusal of an old trust proof and reissue of the original accepted record under current authority. [Turnover pilot](#concurrent-checkout-and-reviewer-turnover-pilot) |
| Confirm a membership update reached a returning peer | A publisher missed two updates, received the latest, and returned a signed receipt for the exact current membership. The operator verified replay and historical receipt behavior. [Membership receipts](#checkout-updates-membership-receipts-and-incremental-recovery) |
| Resume review after losing a Store | A replacement reviewer matched the archive checkpoint, received a newer accepted invitation, and identified the exact accepting record before signing. An outstanding proposal needed redelivery and another review. [Replacement review shift](#large-handoffs-archive-boundaries-and-a-replacement-review-shift) |
| Approve, self-approve, withdraw or block | Independent approval and the self-approval refusal to satisfy policy were exercised in the trial. Withdrawal, blockers and renewed eligibility have targeted tests. A human review-policy recovery drill remains open. [Review workflow tests](../../../python/tests/test_review_workflow.py) |
| Accept, retry after losing the response, or reconnect after accepting independently | Blind and scripted trials observed exact replay. Two isolated Stores independently accepted conflicting changes and verified an independently approved join. [Carry and reconnect pilot](#carry-and-reconnect-pilot) · [Governed reconciliation tests](../../../python/tests/test_governed_reconciliation.py) |
| Keep working in a checkout after shared history advances | A fresh participant previewed and applied an exact intermediate record. A second participant carried dirty private work in place and explicitly resolved an overlap. Confirmations retained earlier Saves, and replay kept the working result. [Returning contributor trial](#returning-to-work-and-maintaining-a-long-lived-store) |
| Back up, recover an exact Save on a clean device, or use incorrect pins | Fresh recipients recovered exact private bytes. In the outage trial, local recovery kept edits without a new archive receipt, while a fresh Store recovered the earlier covered Save. Lost recovery material and long-term retention still warrant a pilot. [Outage trial](#restore-interruption-during-a-backup-outage) · [Backup drill](V2_TEAM_BOOTSTRAP_QUALIFICATION.md#follow-up-backup-recovery-drill) |
| Create a second backup and recover it after reconnecting a missing base | The incremental backup reused encrypted objects from a verified full archive. Independent local and guest recovery opened both Saves from the two archives and matched the binary checksum. [Incremental recovery trial](#checkout-updates-membership-receipts-and-incremental-recovery) |
| Keep working when full and incremental archives reach their Save limit | Standalone archives can cover later private Saves and replace a retired private Save receipt after exact coverage verification. The rotation trial recovered two Saves with the retired archive and another range offline. [Archive rotation results](#busy-editing-archive-rotation-and-a-release-rehearsal) |
| Get a usable checkout quickly after losing a Store | The recovery trial opened the archived cursor directly and retained the exact source reference. The full recovery path also restored earlier history with exact references. [Recovery measurements](#returning-to-work-and-maintaining-a-long-lived-store) |
| Free storage and rotate a full archive with active dependencies | The operator checked Store capacity, reclaimed a proven orphan, and retired the dependent incremental before its base. Exact working files and the archived data stayed intact. [Storage trial](#returning-to-work-and-maintaining-a-long-lived-store) |
| Recover a snapshot displaced by restore, quarantine it or purge native data | Guest tests verified archive-backed retirement, explicit quiescence and interruption replay. Tests cover missing archive contents and a changed stage. [Purge tests](../../../python/tests/test_restore_stage_retirement.py) |
| Continue everyday work across shifts with separately authorized participants | A one-machine pilot exercised watcher interruption, a stale dock proposal, a full archive destination, offboarding and a reviewer handoff. A live week of ordinary work remains open. [Shift handoff](#shift-handoff-with-a-full-backup-destination) |

The one-machine pilots exercise exchange, review, offboarding and checkout
continuation on the supported Linux profile. Ordinary team use and a human
newcomer run remain open.
