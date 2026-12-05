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
`workflow-pin-authority` and `workflow-policy`. The standard two-person
`team init` accepts one publisher key. Multiple publisher keys and
offboarding currently require prepared governance material.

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
recognized the conflict. The single-revision preview for a removed author
still stops at the current review-policy refusal.

The operator driver made 35 checked CLI invocations, including 11 expected
refusals. The signing and review
change passed 22 focused tests, Ruff, strict mypy and documentation link
checks. The two actors and two reviewer tasks used independent sessions and
disposable Stores on one host. Offline exchange was simulated by withholding
the signed update from Alpha and a stale peer.
[Authority proof tests](../../../python/tests/test_authority_bundle.py) ·
[Review workflow tests](../../../python/tests/test_review_workflow.py)

## Coverage matrix

| User activity or condition | Evidence and remaining question |
| --- | --- |
| Install from an offline wheel and initialize an ordinary project | Earlier blind setup installed from a supplied wheel and initialized an existing project. The human newcomer run remains open. [Blind setup trial](V2_AUTOSAVE_AND_CONFLICT_ITERATION.md#follow-up-blind-team-workflow) |
| Install with the wrong interpreter, SQLite build or mount | The native runtime gate checks the supported configuration. macOS, Windows and other filesystems remain outside this release profile. [Install guide](../../INSTALL.md) |
| Start in a populated directory with ignored files, a copied marker or another VCS | The native tests exercise ignore rules and refused attachment placement. Preserving existing V1 history involves a separate migration task. [Ignore tests](../../../python/tests/test_managed_ignore.py) · [Contextual CLI tests](../../../python/tests/test_contextual_cli.py) |
| Edit, add, rename or delete files and inspect a working diff | Earlier CLI and watcher trials exercised live edits, exact Saves, editor-style replacement, and restart after a rename. [Contextual CLI tests](../../../python/tests/test_contextual_cli.py) · [Automatic Save trial](V2_AUTOSAVE_AND_CONFLICT_ITERATION.md#automatic-save-feedback) |
| Work with binary files, executable bits, empty directories or symlinks | The distinct-key trial exercised binary review and exact acceptance. The fresh archive drill reproduced executable bits, empty directories and symlinks. [Recovery drill](V2_TEAM_BOOTSTRAP_QUALIFICATION.md#follow-up-backup-recovery-drill) |
| Watcher starts, stops, blocks, restarts, wakes, or loses event hints | A live systemd trial covered the first four cases. Native tests cover worker death, missed events, overflow and a simulated wake-clock jump. A long-running laptop pilot remains open. [Watcher tests](../../../python/tests/test_managed_service.py) |
| Busy build, scan limits or resource loss | CLI tests verify scan-limit diagnostics and the previous Save. Restore tests exercise storage exhaustion. The 10,000-file warm Save fixture has passed and failed on the reference host in different runs. Sustained build workloads need measurement. [Scan tests](../../../python/tests/test_contextual_cli.py) · [Interrupted restore tests](../../../python/tests/test_restore_executor_qualification.py) · [Save timings](V2_AUTOSAVE_AND_CONFLICT_ITERATION.md#save-verification-performance) |
| Preview a restore, keep editing, apply a fresh confirmation or retry a stale one | The CLI regression checks the stale refusal, the new preview and the retained private Save. [Restore CLI tests](../../../python/tests/test_contextual_cli.py) |
| Interrupt restore in Prepared, Applying, Safety or purge | Native process-kill fixtures and guest reboots exercised recovery, containment and replay. A live human recovery drill remains open. [Guest reboot results](V2_TEAM_BOOTSTRAP_QUALIFICATION.md#recovery-across-boots) |
| Restart with a remounted or substituted workspace | Native tests exercise rebind and refusals for mismatched markers or volumes. The recovery run also enrolled an older legitimately pinned workspace. [Rebind tests](../../../python/tests/test_managed_rebind.py) · [Guest reboot results](V2_TEAM_BOOTSTRAP_QUALIFICATION.md#recovery-across-boots) |
| Hand off private work to another local agent or retry after a lost response | Exact references and separate Spaces were exercised after the first sender died. The successor's work and the sender's later work stayed separate. [Handoff CLI tests](../../../python/tests/test_contextual_cli.py) |
| Start a team and invite a peer from a populated private project | The CLI trial verified an empty private-to-shared boundary. The two-key setup has crash and concurrent initializer tests. [Setup tests](../../../python/tests/test_team_init.py) |
| Parallel contributors publish disjoint work or competing changes | Blind agents accepted disjoint documents together. Separate trials exercised overlapping text and binary inspection and acceptance of a selected alternative. [Blind team trial](V2_AUTOSAVE_AND_CONFLICT_ITERATION.md#follow-up-blind-team-workflow) · [Composition tests](../../../python/tests/test_reference_composition.py) |
| Share only chosen paths or intentionally remove a path | Prior collaboration and projection tests cover selected paths and explicit deletion. The distinct-key trial kept private notes out of the accepted checkout. [Projection tests](../../../python/tests/test_public_projection.py) |
| Receive the wrong artifact, corrupt material, a stale proof or a duplicate | Unit and integration tests cover pinned receipt, tampering and immutable replay. The distinct-key trial verified wrong revision IDs and attempted authority rollback. [Incremental history tests](../../../python/tests/test_reference_incremental.py) · [Authority tests](../../../python/tests/test_authority_bundle.py) |
| Receive or publish through a real remote connection | Operator-managed HTTPS is documented. The blind workflows here used local exchange files. A two-machine trial should cover intermittent connections, partial transfers, and trust-pin delivery. [Supported exchange workflow](../CLI_WORKFLOWS.md#share-paths-from-a-save) |
| Use different publisher keys and remove one while a revision is in flight | The trial above covers attribution, one revoked publisher, a retained publisher, an ungranted key and a separate reviewer. Blind onboarding, rotation and offboarding using only everyday team commands remain open. |
| Approve, self-approve, withdraw or block | Independent approval and the self-approval refusal to satisfy policy were exercised in the trial. Withdrawal, blockers and renewed eligibility have targeted tests. A human review-policy recovery drill remains open. [Review workflow tests](../../../python/tests/test_review_workflow.py) |
| Accept, retry after losing the response, or reconnect after accepting independently | Blind and scripted trials observed exact replay. Diverged accepted heads and governed reconciliation have store fixtures. Two independent reviewers racing on different machines remains a useful end-to-end exercise. [Governed reconciliation tests](../../../python/tests/test_governed_reconciliation.py) |
| Back up, recover an exact Save on a clean device, or use incorrect pins | A fresh guest and a separate blind reviewer recovered private bytes. A wrong manifest pin left the clean Store absent. Lost recovery material and long-term retention with real operator practice still warrant a pilot. [Backup drill](V2_TEAM_BOOTSTRAP_QUALIFICATION.md#follow-up-backup-recovery-drill) |
| Recover a snapshot displaced by restore, quarantine it or purge native data | Guest tests verified archive-backed retirement, explicit quiescence and interruption replay. Tests cover missing archive contents and a changed stage. [Purge tests](../../../python/tests/test_restore_stage_retirement.py) |
| Continue everyday work for a week with several separately authorized agents | Open. A pilot should record retries, manual trust handoffs, misread status, publisher offboarding and recovery attempts during ordinary work. |

The largest usability gap is governance setup and offboarding. The
underlying exact operations work with signed inputs. A team pilot should
measure whether operators can issue and distribute a membership change
and understand who is still running with the old authority.
