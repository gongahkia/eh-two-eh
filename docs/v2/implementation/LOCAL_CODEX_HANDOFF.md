# Yeokcham V2 local engineering handoff

Yeokcham preserves work in independent Spaces, retains exact immutable Saves, and lets people decide which work to combine. Preserve canonical content IDs, original request keys and results, independent history, and unexpected working files. SQLite owns mutable metadata. A SQL row alone cannot establish a filesystem result. Continue safe scoped development locally under the owner's standing authorization. Real-data application, migration, external publication and destructive recovery require direct consent.

## Current baseline

At `86bfa4ad1ae8e22d29105c94cc178d8dfd945a1d`, the pending-aware detached store admits fresh `detached-pending-v1` stores, maintains exact Save requests and roots, and exposes history and detached drafts. The earlier matching private store remains supported. Ordinary native observation, manual Save and restore preview use their existing restricted entry points. [Detached contract](M2_3B1_PENDING_CONTRACT.md) · [Observation](M2_1_OBSERVATION_CONTRACT.md) · [Preview](M2_2_ACTION_CONTRACT.md)

M2.3B.2 qualified absent-only reference provisioning, attached scope and cooperative crash recovery on local Btrfs. Its attachment-control, SQL profile and production readiness gates remained partial. A raw activation row could make an exact installation appear active before parent sync. The prior run recorded 601 Python tests and 553 Hypothesis examples. The checkout started with the two M2.3B.2 documents and boundary probe untracked and no staged or tracked modifications. [Attachment contract](M2_3B2_ATTACHMENT_CONTRACT.md) · [Qualification](M2_3B2_QUALIFICATION.md)

## Latest milestone

M2.3B.5 records durable restore Plan intent in fresh `attached-plan-intent-v1` stores. An immutable request key binds the Space, exact attachment, current Save preimage and selected historical Save/State in one SQLite database. Retries resolve the original record after later Saves or relocation. The record retains both historical roots and carries no execution phase. Full executable Plan preparation still requires a verified attached observation, safety State and staged action inventory. [Intent report and commands](M2_3B5_RESTORE_PLAN_INTENT_REPORT.md) · [Store API](../../../python/src/yeokcham/restore_plan_store.py)

M2.3B.4 passed writable admission, absent-only publication and original-token retry for `attached-reference-v1`. The separate reader exposes historical Saves and drafts when native placement differs. The older attached, detached-pending and private v1 profiles retain their exact formats. Executable restore **BLOCKED**, v1-to-v2 migration **BLOCKED**. [Writer qualification](M2_3B4_ATTACHMENT_WRITER_REPORT.md) · [Reader qualification](M2_3B3_ATTACHMENT_READER_REPORT.md)

The qualified host is Linux x86-64 `7.2.15-1-omarchy`, glibc 2.44, local noatime Btrfs `/home`, CPython 3.14.8 and the exact SQLite 3.54.0 build. Use an admitted test interpreter. Keep Btrfs fixtures and logs outside the checkout. Run pytest with `PYTHONPATH=python/src`, `PYTHONDONTWRITEBYTECODE=1`, a disposable `HYPOTHESIS_STORAGE_DIRECTORY`, `-p no:cacheprovider` and an external `--basetemp`. Run Ruff lint/format, strict mypy and `make docs-check`.

The full regression passed 666 Python tests and 553 Hypothesis examples. The rollback tests include the regression for writer-owned reads after SQLite leaves a cold journal. Independent readers retain strict journal refusal. The Plan intent report records the verification commands, retained controls and installed-wheel smoke test.

## Resume here

1. Verify HEAD, index and working tree. Preserve qualification records, original OCaml implementation, frozen content vectors and existing store formats.
2. Read the Plan intent report and executable Plan contract. Qualify attached observation and retained staging before assembling an executable Plan. Recheck the recorded attachment, Space preimage and State roots before publishing new ownership.
3. Keep one authoritative SQLite writer. Bind the next durable operation and its safety and retention records to the original key. Define Prepared, Applying, Materialized, Committed, Completed and Paused transitions before any native restore action. Verify interrupted transitions with independent process- and byte-level oracles in fresh disposable stores. [Operation contract](M2_3A_OPERATION_CONTRACT.md) · [Historical defect](M2_0_COPYOUT_DIAGNOSIS.md)

Use [D1](../D1_PRODUCT_RFC.md) for product journeys and [D4](../D4_BLOCKER_RESOLUTION.md) for normative independent continuation, exact selection and path-local composition. The V1 implementation ledger is historical evidence. Record later Python phases in this handoff and their scoped reports.
