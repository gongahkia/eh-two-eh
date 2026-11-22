# Yeokcham V2 local engineering handoff

Yeokcham preserves work in independent Spaces, retains exact immutable Saves, and lets people decide which work to combine. Preserve canonical content IDs, original request keys and results, independent history, and unexpected working files. SQLite owns mutable metadata. A SQL row alone cannot establish a filesystem result. Continue safe scoped development locally under the owner's standing authorization. Real-data application, migration, external publication and destructive recovery require direct consent.

## Current baseline

At `86bfa4ad1ae8e22d29105c94cc178d8dfd945a1d`, the pending-aware detached store admits fresh `detached-pending-v1` stores, maintains exact Save requests and roots, and exposes history and detached drafts. The earlier matching private store remains supported. Ordinary native observation, manual Save and restore preview use their existing restricted entry points. [Detached contract](M2_3B1_PENDING_CONTRACT.md) · [Observation](M2_1_OBSERVATION_CONTRACT.md) · [Preview](M2_2_ACTION_CONTRACT.md)

M2.3B.2 qualified absent-only reference provisioning, attached scope and cooperative crash recovery on local Btrfs. Its attachment-control, SQL profile and production readiness gates remained partial. A raw activation row could make an exact installation appear active before parent sync. The prior run recorded 601 Python tests and 553 Hypothesis examples. The checkout started with the two M2.3B.2 documents and boundary probe untracked and no staged or tracked modifications. [Attachment contract](M2_3B2_ATTACHMENT_CONTRACT.md) · [Qualification](M2_3B2_QUALIFICATION.md)

## Latest milestone

M2.3B.14 admits explicit **Recovery** in fresh `attached-recovery-v1` stores. It pins the current live tree and earlier private stage under the original paused owner, and admits the next generation only after confirmation of the exact intent and a fresh evidence check. The Space remains owned at this boundary. [Recovery report](M2_3B14_RESTORE_RECOVERY_REPORT.md) · [Recovery API](../../../python/src/yeokcham/restore_recovery_store.py)

M2.3B.13 records **Cancelled** in fresh `attached-cancelled-v1` stores. The writer verifies the unmoved Prepared files and staging slots. One SQLite transaction retains the Plan and pins, preserves the consumed safety reservation, and releases the Space. A cancel request after Applying confirmation pauses under the existing owner. The original key and serial replay either outcome. [Cancel restore report](M2_3B13_RESTORE_CANCELLED_REPORT.md) · [Cancellation API](../../../python/src/yeokcham/restore_cancelled_store.py)

M2.3B.12 records **Done** (`Completed`) in fresh `attached-completed-v1` stores. The writer verifies the displaced originals in their private slots. One SQLite transaction records final retention, transfers its pins and releases the Space. The original key replays the historical receipt even after later work. [Done report](M2_3B12_RESTORE_COMPLETED_REPORT.md) · [Completed API](../../../python/src/yeokcham/restore_completed_store.py)

M2.3B.11 records **Switched** (`Committed`) in fresh `attached-committed-v1` stores. One SQLite transaction publishes any reserved safety Save, selects the exact target Save, advances the Space version and records the original-key receipt. The safety Save uses the pre-restore Save as its parent. [Switched report](M2_3B11_RESTORE_COMMITTED_REPORT.md) · [Committed API](../../../python/src/yeokcham/restore_committed_store.py)

M2.3B.10 verifies the complete live target and every displaced original before Materialized in fresh `attached-materialized-v1` stores. The proof binds the original Plan, fresh Observation, exact acknowledged pairs and a pinned retained-slot State. Original-key retry returns the same historical receipt. Cursor selection and safety Save publication still gate Committed. [Materialized report](M2_3B10_RESTORE_MATERIALIZED_REPORT.md) · [Materialized API](../../../python/src/yeokcham/restore_materialized_store.py)

M2.3B.9 applies verified generation-zero actions in fresh `attached-applying-v1` stores. The exact confirmation is durable before a move. Each action preserves its actual displaced originals in the reserved slot, and an interrupted action is classified physically before retry under the original key. Prepared and Applying ownership, safety States and acknowledged post-pairs stay retained. Full target and retained-original closure still gate Materialized. [Applying report](M2_3B9_RESTORE_APPLYING_REPORT.md) · [Applying API](../../../python/src/yeokcham/restore_applying_store.py)

M2.3B.8 admits verified generation-zero staging through Prepared in fresh `attached-prepared-v1` stores. The writer seals the Plan and native action inventory, publishes a private stage without replacement, rechecks both sides, and atomically records exclusive ownership and any safety sequence reservation. Actual originals stay at their live paths through Prepared, bound to their exact retained slots for later Applying. [Prepared report](M2_3B8_RESTORE_PREPARED_REPORT.md) · [Prepared API](../../../python/src/yeokcham/restore_prepared_store.py)

M2.3B.7 retains exact baseline, target and sampled working States under the original restore operation in fresh `attached-retention-v1` stores. A checkpoint captures unsaved bytes with a verified attached observation and can be replayed by its original capture key. Recovery can read prior checkpoints and the bytes of paths an eventual restore would displace after the live attachment moves. Physical stage and displaced-original ownership still gate Prepared. [Retention report and commands](M2_3B7_RESTORE_RETENTION_REPORT.md) · [Retention API](../../../python/src/yeokcham/restore_retention_store.py)

M2.3B.6 tracks restore work in fresh `attached-operation-tracking-v1` stores. The original Plan key locates one immutable operation with append-only preparation, pause and retry events. The caller supplies the expected serial. Lost responses replay the exact historical event. Recovery inspection checks the current Space preimage, attachment placement and retained State closures independently. [Tracking report and commands](M2_3B6_RESTORE_OPERATION_TRACKING_REPORT.md) · [Operation API](../../../python/src/yeokcham/restore_operation_store.py)

M2.3B.5 records durable restore Plan intent in fresh `attached-plan-intent-v1` stores. The exact attachment, current Save preimage, target Save and original key are retained together. Full executable Plan preparation still requires a verified attached observation, safety State and staged action inventory. [Intent qualification](M2_3B5_RESTORE_PLAN_INTENT_REPORT.md)

M2.3B.4 passed writable admission, absent-only publication and original-token retry for `attached-reference-v1`. The separate reader exposes historical Saves and drafts when native placement differs. The older attached, detached-pending and private v1 profiles retain their exact formats. Executable restore **BLOCKED**, v1-to-v2 migration **BLOCKED**. [Writer qualification](M2_3B4_ATTACHMENT_WRITER_REPORT.md) · [Reader qualification](M2_3B3_ATTACHMENT_READER_REPORT.md)

The qualified host is Linux x86-64 `7.2.15-1-omarchy`, glibc 2.44, local noatime Btrfs `/home`, CPython 3.14.8 and the exact SQLite 3.54.0 build. Use an admitted test interpreter. Keep Btrfs fixtures and logs outside the checkout. Run pytest with `PYTHONPATH=python/src`, `PYTHONDONTWRITEBYTECODE=1`, a disposable `HYPOTHESIS_STORAGE_DIRECTORY`, `-p no:cacheprovider` and an external `--basetemp`. Run Ruff lint/format, strict mypy and `make docs-check`.

Regression checks passed all 809 Python tests and 553 Hypothesis examples. The installed wheel recovered an explicitly confirmed generation after a lost reply, read its pinned live and retained bytes, and kept the original Space owner. SQLite can retain a cold journal after recovery. Independent readers retain strict hot-journal refusal.

## Resume here

1. Verify HEAD, index and working tree. Preserve qualification records, original OCaml implementation, frozen content vectors and existing store formats.
2. Read the Recovery report before extending the restore lifecycle. The next execution edge uses the confirmed keep-current generation and the operation contract’s zero-action Materialized proof requirements.
3. Keep one authoritative SQLite writer. Preserve the retained originals, exact receipt history and later private working-tree changes across recovery. Qualify new transitions with independent process, byte and SQL checks. [Operation contract](M2_3A_OPERATION_CONTRACT.md) · [Historical defect](M2_0_COPYOUT_DIAGNOSIS.md)

Use [D1](../D1_PRODUCT_RFC.md) for product journeys and [D4](../D4_BLOCKER_RESOLUTION.md) for normative independent continuation, exact selection and path-local composition. The V1 implementation ledger is historical evidence. Record later Python phases in this handoff and their scoped reports.
