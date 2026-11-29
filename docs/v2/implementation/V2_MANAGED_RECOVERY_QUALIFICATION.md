# Cross-boot restore and managed archive qualification

## Resume Applying on the original volume

The existing restore commands can continue a confirmed Applying operation
after reboot on an enrolled Btrfs Space. The writer resamples the attachment
ancestry, marker and private stage against the enrolled filesystem and
subvolume. It checks the exact next pre-pair or post-pair using the native
identities from the current mount. Observations and receipts retain the
confirmed plan's original identity. Materialization independently verifies
the whole target and retained originals before switching the Save cursor.

The guest killed the writer after exchange and both parent syncs. After
reboot, a substitute inode with identical bytes caused a pause and the
existing `restore-resume` refused it. After the fixture put the original
back, resume acknowledged the existing post-pair and completed. The probe
verified both native inodes and replayed the Done receipt by the original key.
A separate cut immediately before exchange resumed from the pre-pair and
verified that the two original inodes changed sides exactly once.
The probe modes are `--applying-pre` and `--resume-applying`.
[Interruption probe](../../../python/tests/native_qualification/interrupted_boot_probe.py)

## Restore the saved safety State

The first Restore safety generation uses the existing Recovery confirmation
and the same enrolled-volume proof. It verifies the original stage and
stages fresh copies of the safety State. Recovery retains the original
displaced bytes and the version displaced by the numbered Safety move.

A three-boot fixture killed the ordinary writer before acknowledging the
first exchange. On boot two it confirmed Restore safety and killed the
Safety writer after syncing the numbered exchange. Boot three completed
the same confirmation and replayed Done. The fixture verified both
retained stages and the inode of the installed safety copy. Later numbered
generations and bare-metal interruption remain to be qualified.
The three-boot probe mode is `--interrupt-safety`.
[Safety implementation](../../../python/src/yeokcham/restore_safety_store.py)

## Restore directory visibility

A rule edit can hide a previously visible directory and leave its subtree
physically in place. The checkpoint retains the previously visible content.
A rule edit can also reveal a target directory when its native name is
absent. Restore publishes the rule edits before installing the target
subtree with no replacement. Both cases can exchange an active program
with a comment-only program if the rule-file inventory is unchanged.

The fixtures verified that hiding preserved every sampled inode and byte,
including an already ignored file inside the directory. They also refused
to expose an existing ignored directory, then installed the entire target
subtree after the fixture removed its separate private directory.
[Directory visibility fixtures](../../../python/tests/test_managed_ignore.py)

## Managed archive and recovery key

`provision_recovery_key` generates a 32-byte secret and publishes the
account- and repository-bound file under an operator-supplied private
directory descriptor. Provisioning requires a Linux filesystem that
supports `O_TMPFILE` and durable directory sync. The writer syncs the unnamed
temporary inode, then links it to the selected name. An occupied name is
validated before use. A retry syncs the directory and returns the same key.
The same file can unwrap keys for successive archive epochs of that
account and repository. The fixture covered concurrent provisioning,
interruption before directory sync, scope mismatch and epoch rotation.
[Recovery key primitives](../../../python/src/yeokcham/archive_recovery_key.py)

For the archive and governed workflow profiles, private history manifest
version 2 covers the verified immutable closure of the exact completed
SQLite image. The version uses the same five fields as version 1. The
first field is 2 and the object inventory covers independently enumerated
typed roots, including durable Pending Saves and pinned Recovery States
and evidence. `read_archive_objects` collects that closure from the pinned
image. The signed receipt covers the exact encrypted manifest. The reader
refuses a signed manifest that omits a root required by the image.

`recover_archive_objects` reads the authenticated metadata and objects
without opening the source store. A paused restore's archived stage bytes
are available from its pinned State. Repository installation still
refuses an active in-place restore. A fresh history install can replay
an original Pending Save when the archive covers its full closure.
The fresh guest received encrypted artifacts, public receipt material and
the separately provisioned fixture key. It recovered the paused stage's
bytes and replayed the original Pending Save in a fresh store.
[Archive verification](../../../python/src/yeokcham/archive_coverage.py) · [Object recovery](../../../python/src/yeokcham/archive_receipt.py)

## Reclaim unrooted managed objects

The existing reclamation API accepts the rebound restore, archive and
governed workflow profiles. It verifies Save and attachment roots, active
and historical restore States and proof objects, and governed history
and archive pins under the exclusive publication gate. The fixture
refused reclamation when an Applying proof object was missing and
preserved the displaced native file through quarantine, purge and Done.
An independent governed fixture confirmed that public-only snapshot roots
were present in the archive object inventory and excluded from reclamation.

Physical native stages remain with their operation. Releasing an
original still requires a durable retirement rule and proof of which
exact native bytes survive. Production hardware-custody qualification
also requires the operator's actual signer. The existing signing path
verifies the pinned Ed25519 key and exact signature bytes.
[Typed root inventory](../../../python/src/yeokcham/retained_roots.py)

## Verification

The regression audit matched all 1,408 collected Python tests to passing
receipts across ten groups, with zero skips. One test process was terminated
during the initial parallel run. Its group passed on rerun. The groups
affected by the last ignore and archive fixture changes also passed on
rerun. Ruff lint and formatting, strict mypy and documentation links passed.
Reboot and fresh-device tests used disposable Linux/Btrfs guests. The
ThinkPad stayed running.
