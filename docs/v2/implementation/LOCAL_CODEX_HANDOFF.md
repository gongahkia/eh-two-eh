# Yeokcham V2 local engineering handoff

Yeokcham preserves work in independent Spaces, retains exact immutable Saves, and lets people decide which work to combine. Preserve canonical content IDs, original request keys and results, independent history, and unexpected working files. SQLite owns mutable metadata. A SQL row alone cannot establish a filesystem result. Continue safe scoped development locally under the owner's standing authorization. Real-data application, migration, external publication and destructive recovery require direct consent.

## Current baseline

At `86bfa4ad1ae8e22d29105c94cc178d8dfd945a1d`, the pending-aware detached store admits fresh `detached-pending-v1` stores, maintains exact Save requests and roots, and exposes history and detached drafts. The earlier matching private store remains supported. Ordinary native observation, manual Save and restore preview use their existing restricted entry points. [Detached contract](M2_3B1_PENDING_CONTRACT.md) · [Observation](M2_1_OBSERVATION_CONTRACT.md) · [Preview](M2_2_ACTION_CONTRACT.md)

M2.3B.2 qualified absent-only reference provisioning, attached scope and cooperative crash recovery on local Btrfs. Its attachment-control, SQL profile and production readiness gates remained partial. A raw activation row could make an exact installation appear active before parent sync. The prior run recorded 601 Python tests and 553 Hypothesis examples. The checkout started with the two M2.3B.2 documents and boundary probe untracked and no staged or tracked modifications. [Attachment contract](M2_3B2_ATTACHMENT_CONTRACT.md) · [Qualification](M2_3B2_QUALIFICATION.md)

## Latest milestone

M2.3B.4 writable admission, absent-only publication and original-token retry **PASS** for the exact `attached-reference-v1` profile. `AttachmentWriter` initializes a fresh store, registers a Space, and publishes an independently verified empty image. Replay checks the retained original key and token, re-proves the sealed image, syncs both parents, and confirms the exact SQLite row. A changed image requires recovery, including when SQLite records activation. The independent reader reports recorded phase and current placement separately, and still exposes historical Saves and drafts. Executable restore **BLOCKED**, v1-to-v2 migration **BLOCKED**. [Writer report and commands](M2_3B4_ATTACHMENT_WRITER_REPORT.md) · [Writer API](../../../python/src/yeokcham/attachment_writer.py) · [Reader qualification](M2_3B3_ATTACHMENT_READER_REPORT.md)

The qualified host is Linux x86-64 `7.2.15-1-omarchy`, glibc 2.44, local noatime Btrfs `/home`, CPython 3.14.8 and the exact SQLite 3.54.0 build. Use an admitted test interpreter. Keep Btrfs fixtures and logs outside the checkout. Run pytest with `PYTHONPATH=python/src`, `PYTHONDONTWRITEBYTECODE=1`, a disposable `HYPOTHESIS_STORAGE_DIRECTORY`, `-p no:cacheprovider` and an external `--basetemp`. Run Ruff lint/format, strict mypy and `make docs-check`.

Final verification passed 648 Python tests, including 24 writer cases, 553 Hypothesis examples, all 30 retained native cases and 15 recovery reference groups. The two retained attachment probes and installed-wheel tests passed. Keep the prior qualification files and all external work. The writer adds one adapter and its tests. The scoped edits share profile initialization, canonical controls, reader evidence and native marker checks. The v1 and detached-pending-v1 stored formats retain their original readers and write entry points.

## Resume here

1. Verify HEAD, index and working tree. Preserve the prior M2.3B.2–M2.3B.4 files, original OCaml implementation, frozen content vectors and existing store formats.
2. Read the writer report and attachment and pending-aware contracts. Start executable-operation ownership with exact independently admitted attachment and original-key SQL identity. Keep one authoritative SQLite writer. Define durable Prepared, Applying, Materialized, Committed, Completed and Paused transitions and retention pins before any native restore action.
3. Verify exact State roots, original request keys, displaced bytes and interrupted transitions through independent process- and byte-level oracles in fresh disposable stores. Keep historical reads independent of attachment mismatch. Attached observation and manual Save integration remain separate. The historical OCaml copy-out defect and Python executor isolation remain open. [Operation contract](M2_3A_OPERATION_CONTRACT.md) · [Historical defect](M2_0_COPYOUT_DIAGNOSIS.md)

Use [D1](../D1_PRODUCT_RFC.md) for product journeys and [D4](../D4_BLOCKER_RESOLUTION.md) for normative independent continuation, exact selection and path-local composition. The V1 implementation ledger is historical evidence. Record later Python phases in this handoff and their scoped reports.
