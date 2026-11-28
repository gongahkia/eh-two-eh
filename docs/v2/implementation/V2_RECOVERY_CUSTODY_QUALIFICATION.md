# Reboot Recovery, custody and reclamation

## Recover an interrupted restore on an enrolled Space

When a reboot interrupts an unmoved Prepared restore, `restore-cancel`
requalifies the original operation by key and serial. The guest replayed
the cancellation, verified the live inode, unsaved bytes and staged target,
and then explicitly rebound the Space. Its next Save skipped the released
safety reservation while preserving the prior Save.

On the original Btrfs filesystem and subvolume, an operator can use the
existing Keep current Recovery path after reboot. Retry the original restore
to record or read its pause. Use its original key and current serial with
`restore-recovery-plan --mode keep-current`. Pass that exact confirmation to
`restore-recover`. Recovery samples the enrolled attachment, marker,
ancestry, private stage and displaced originals before accepting the live
State. It compares fresh native identities on the mounted filesystem and
keeps the recorded operation and proof identities.

The two-boot probe killed the writer after exchanging a file and syncing
both parents, before acknowledgment. The guest refused a substitute inode
holding the same displaced bytes. It copied the last acknowledged Save to
an absent directory, then used explicit Recovery to keep the installed
State, retain the displaced unsaved bytes, complete the original operation
and replay its Done result. Ordinary rebind stayed fenced until completion.
Resume of ordinary Applying, Restore safety across boot, and later numbered
Recovery generations remain outside this path.
[Guest probe](../../../python/tests/native_qualification/interrupted_boot_probe.py)

## Resume an existing-directory adoption

New adoption claims on qualified Btrfs record the filesystem and subvolume
IDs alongside the original native handles. After reboot, repeat the same
`attach --adopt` request with its original paths, key and token. The writer
qualifies the existing directory and exact initial State, then completes a
verified claim, sealed stage or installed marker. The attachment activation
and its new mounted binding commit together. An unexpected unsealed stage,
different native identity or changed tracked content requires Recovery.
Older claims without stable volume evidence retain their original scope.

The guest probes cut the adopter after the Claim, Seal and marker
publication boundaries. Each recovered Save 0 and replayed the same
attachment after later edits. They also checked refusal after an
intervening edit and preservation of an unexpected unsealed stage.
[Adoption implementation](../../../python/src/yeokcham/attachment_adoption.py)

## Restore ignore edits that change file visibility

An exact restore between active rule sets can hide a previously visible
working leaf while leaving its native bytes and inode in place. The
pre-restore checkpoint retains the visible content. The staging proof
checks the rule exchange order and refuses changes that expose existing
ignored content. The qualification restored a tracked file to the target,
hid a different unsaved file by exchanging the rules, and verified both
the target Save and the unsaved file's original bytes and inode. Revealing
a target leaf is supported when its native path is absent. The writer
publishes the retained rules before creating that leaf without replacement.
A fixture refused an existing ignored file at the target path. Another
inserted new ignored work immediately before the rule exchange. The writer
paused with the old rules and new file intact, then completed after the
fixture removed its own addition and explicitly resumed the operation.
Directory visibility changes still require separate proof.
[Ignore fixtures](../../../python/tests/test_managed_ignore.py)

## Use an external key for review policy

`workflow-policy POLICY --signer-socket SOCKET` uses the independently
pinned authority root with an explicitly selected OpenSSH agent. An already
installed policy replays after the key is unloaded. For a new policy, the
writer checks the repository, active epoch and expected parent before
requesting the signature and rechecks them before commit. The existing
detached `--signature` path supports offline signing.

The integration fixture unlocked a passphrase-protected Ed25519 key in a
disposable OpenSSH agent, signed and installed a policy, removed the key,
and verified both exact replay and refusal to install a successor. Production
hardware custody, key provisioning and operator recovery remain separate
qualification work.
[Protected signer fixture](../../../python/tests/test_review_workflow.py)

## Install private and governed accepted history together

The archive installer accepts an optional independently pinned governed
history offer. It matches the offer against the completed encrypted SQLite
image's selected record, accepted heads, exact graph, authority and review
receipts. It verifies and installs the accepted history and covered private
Saves together into an absent destination. Original Save and draft keys,
draft dispositions and covered Pending requests survive. The recovered
repository has no live attachment claims. The installer refuses a valid
but older public checkpoint, a wrong recovery key and an existing recovery
whose retained object closure is incomplete.

A fresh Linux guest recovered an addressed governed offer and the matching
encrypted archive. It independently verified the accepted head, exact
private content, draft identities and dispositions, and replayed the
covered Pending request. It received fixture recovery material and public
pins without the source repository or its signing key.

This installation covers private linear Saves, detached restore drafts
and governed accepted history. Native stages, uncovered Pending work and
public candidates outside accepted history still need a complete repository
backup contract.
[Archive installer](../../../python/src/yeokcham/archive_install.py)

## Reclaim detached orphans

The detached pending profile can plan reclamation, quarantine exact
unreachable IDs and explicitly purge already quarantined IDs. Each pass takes
the exclusive publication gate and verifies all retained root closures.
Missing Pending content blocks reclamation. A later Save can verify and
republish needed quarantined bytes before acknowledging a new root. Purge
rechecks reachability and refuses any selected ID that became retained.

The fixture interrupted quarantine, completed it after reopen, republished
a needed object graph and verified a subsequent purge refusal for its root.
It preserved an unrelated file and exercised the reader gate. Reclamation
of rooted history, managed stores and physical operation stages remains
gated.
[Reclamation primitives](../../../python/src/yeokcham/detached_reclaim.py)

## Verification

All 1,400 collected Python tests matched passing receipts across ten groups
with no skips. Ruff lint and format checks, strict mypy and the documentation
link check passed. Reboot and fresh-device probes used separate disposable
Linux/Btrfs guest disks. The ThinkPad stayed running.
