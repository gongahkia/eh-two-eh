# Portable restore recovery and archive-backed stage retirement

Yeokcham's ordinary workflow keeps private history quietly, preserves
competing versions, and asks users to select work when they combine or
share it. Recovery follows the same rule. Recovered work uses the ordinary
Save and copy-out primitives. Permanent deletion requires a separate
explicit decision. [Product rules](../D1_PRODUCT_RFC.md) · [Design influences](../../../yeokcham-python-rewrite-research.md#3-from-casey-muratori-remove-source-control-ceremony)

## Resume later Recovery generations

On an enrolled Btrfs Space, Recovery verifies the original volume,
attachment and numbered stages after reboot. It compares handles, bytes
and stage membership in the current mount and keeps the original proof
identities. This applies to replanning and to resuming a confirmed move.

The four-boot fixture interrupted ordinary Applying and the first Safety
move. It refused a same-byte replacement in the first numbered stage,
then prepared generation two under the same restore. A further interruption
before acknowledgment left the exact post-pair. The next boot replayed the
confirmed action and Done. The fixture checked all three displaced versions
and the installed safety copy. A separate run confirmed Keep current
after reboot from a second-generation preview. It preserved the later live
edit and both earlier stages. [Reboot probe](../../../python/tests/native_qualification/interrupted_boot_probe.py)

## Continue recovered work on a fresh device

`recover_archived_restore` selects an exact pinned State by the original
restore operation and Snapshot ID. It verifies the signed archive receipt,
decrypts the completed image, and checks that the State belongs to that
operation. It returns the same snapshot packet used by ordinary Save
import. It rejects an unrelated State even if the archive contains it.

A fresh Linux guest recovered the original working State from an archive
with an active restore, saved it in a new Space and used the existing
copy-out CLI to bring back the original filename and bytes. The source
repository and source signing key were absent. The original operation's
physical moves still require its original mounted volume and identities.
[Archive recovery primitive](../../../python/src/yeokcham/archive_receipt.py)

## Retire an ordinary Done stage

`retire_restore_stage` holds the Space writer lock for each native change.
It first reads back the completed encrypted archive and verifies the exact
Done receipt, archived State and native inventory. The first invocation
moves the stage to an archive-bound quarantine name using exclusive
publication and syncs the parent.

Purge requires a separate explicit invocation and the caller's confirmation
that editors and other filesystem writers have stopped using the Space and
its retained files. The workspace lock excludes concurrent Yeokcham writers
and active restores. The writer verifies the backup again, records the
purge intent with a second synced rename and removes only matching entries.
A retry verifies every remaining member. The exact empty stage directory
records completion, allowing retry without acting on an unrelated directory.
The original Done result and archived data stay available.

Disposable fixtures covered an archive taken before Done, missing archive
ciphertext, a changed stage member, missing quiescence confirmation and a
foreign entry. Process kills after quarantine, after purge authorization,
and partway through deletion preserved the surviving bytes and permitted
replay. The fixture also checked that work saved after Done stayed intact.
A three-boot guest quarantined the stage, rebooted, killed the writer
after deleting one member and rebooted again. The final purge and its
retry preserved the historical Done receipt and the working files.

The retirement path currently admits ordinary completed restore stages in
archive-capable stores. Numbered Recovery stages remain retained. Production
hardware-signer qualification requires a real operator signer. Existing
signing and key-provisioning primitives serve everyday local use.
[Retirement primitive](../../../python/src/yeokcham/restore_stage_retirement.py)

## Verification

The regression audit matched all 1,409 collected Python tests to passing
results with zero skips. One worker was terminated in the parallel run.
Its tests all passed when split into smaller groups. Ruff lint and format,
strict mypy and documentation link checks passed. The reboot and device-loss
checks used disposable Linux/Btrfs guests. The ThinkPad stayed running.
