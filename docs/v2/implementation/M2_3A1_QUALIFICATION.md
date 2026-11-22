# M2.3A.1 reference qualification

**Fresh detached metadata can be separately authorized.** The supported
subset is a new private experimental store, exact Saves, detached
restore drafts, and version-matched inspection. Root attachment and the
attached-operation schema remain partial. V1 migration remains blocked.
The companion contract states exact admission, storage and refusal rules.
[M2.3A.1 contract](M2_3A1_GATE_CLOSURE.md)

## Fresh v2 SQL and process evidence

The scratch DDL creates six STRICT tables and the admitted trigger/index
inventory. Runtime checks reuse the existing Linux/CPython/SQLite/Btrfs
guard. SPACE A and SPACE B used separate exec processes, distinct Space
lock files and shared publication/metadata leases. A child paused in
the pre-COMMIT test before opening its SQLite write transaction. B
published and committed its fully verified canonical Snapshot closure
while A was still held, then exited without returning success to its
caller. Independent metadata queries observed B's committed result and
A's old cursor. A then entered SQL and exited inside its uncommitted
transaction. Reopen found no A Save or request; staged objects can
remain. B's original request key replayed its exact result and refused
different arguments. This is evidence for the detached scope and sampled
lock order. It does not qualify arbitrary simultaneous physical
operations or prove progress under sustained contention.
[Scratch DDL](../../../python/tests/native_qualification/fresh_v2_reference.sql) ·
[Fresh-v2 probe](../../../python/tests/native_qualification/fresh_v2_probe.py)

The focused fresh-v2 run recorded 13 SQL/admission refusals including
delete of retained items, mutation of a request, unqualified cursor
movement, replacing the singleton, cross-Space Save projection, duplicate draft
key, dangling close, attempted use of an absent operation table, two
changed requests attempting one occurrence, COMMIT with an orphan
result, and unknown profile/version. An additional probe preserves and
refuses a sidecar on read-only inspection. The probe includes a real
fresh v2 init with no import, a format/schema reopen, and full CAS
verification of four retained Saves. A subsequent Save makes the
draft context stale. The original draft key still resolves, while a
new key with that stale context and the same key with a different body
refuse. A closed draft retains both underlying Save roots. Exact
candidate/profile parser checks and referential checks run independently
of the phase flags in the previous prototype.

The retained M2.3A test added 33 distinct exercised reference checks.
They include illegal phase and proof-count transitions, duplicate owner
and Plan association, nonmonotonic serial, stale recovery generation,
burned reservation, process interruption at result/transfer and result
ownership. They give evidence for specific predicates of the proposed
attached design. Complete cross-Space evidence FKs, mandatory physical
pre/post verification, shape-to-row checks and all-owner enforcement in
a full attached schema are still open. In the detached schema a physical
action, Materialized proof, stage release or reservation has no storage
and the eventual adapter must return an explicit refusal. Commit uses the
validated Save/root path only. The production native executor remains a
later gate.
[Prior SQL probe](../../../python/tests/native_qualification/operation_sql_probe.py) ·
[Prior proposed full schema](M2_3A_MIGRATION_QUALIFICATION.md)

## Canonical control checks

The nine retained M2.3A byte strings and exact expected SHA-256 hashes
remain unchanged. The original tool passed its **9 literal vector
comparisons and 14 negative cases**. The additional probe passed **63
encoding/shape negatives and one synthetic cross-record mismatch**. For
each of the nine controls the additional negatives cover truncation,
trailing bytes, wrong arity, unsupported version and tag, incorrect
identity width and a tag-specific wrong field. A positive synthetic
bundle verifies repository/Space/operation scope, nested action
inventory, referenced observation digests, exact exchange-role context,
result snapshot, serial bounds and confirmation nonce. A valid-encoding
confirmation with changed nonce refuses this bundle. The table separates
these checks from native predicates that still lack a fully qualified
producer/consumer.

| Controls | Reference-qualified boundary | Open admission predicate |
| --- | --- | --- |
| Plan / Action | Retained canonical bytes, hash, fields, IDs, sorted/disjoint raw path inventory, kind-specific slots and ordinal ownership | Exact live/target/full subtree closure, attachment authority and complete typed SQL projection |
| Observation / Pair | Exact arity, native/mode shape, canonical paths, nulls, role pairing and synthetic links | Independent live native bytes, identity, complete ancestry/flush and changed-byte discrimination against actual actions |
| Materialized / RecoveryIntent | Exact generation/serial shapes, canonical referenced IDs and synthetic proof links | Exact complete action coverage and retained/original bytes, authenticated local recovery decision and current context |
| Confirmation / Request | Exact binding to Plan/nonce and original requested kind/IDs in the bundle | Live local confirmation custody and bound-operation SQL admission |
| Handoff | Exact two different bindings, domain and version fields | Durable cooperative source fence, locator retry and valid destination activation |

The new detached Draft vector is **126 bytes** and has typed digest
`c90d9b46653934d624bc26b12bd62cb7937c35338fd00128d1df49abb5f535ed`.
Its expected CBOR is the concatenation of hexadecimal `8a09015820`,
32 bytes of `72`, `50`, 16 bytes of `77`, `0201025820`, 32 bytes of
`79`, `005820`, and 32 bytes of `78`. The independently constructed
bytes match both encoders. The draft probe also rejects trailing data,
foreign repo, wrong State width, and an executable Plan input. The new
marker vector is **105 bytes**, the concatenation of `860a015820`,
32 bytes of `72`, `50`, 16 bytes of `77`, `50`, 16 bytes of
`00`, `5820`, and 32 bytes of `69`. Digest under the new marker domain
is `e68856289ea5c7be46199cbb5d546648f100a1556e6c75a0b38057e6da84cd0b`.
Both vectors contain deliberately synthetic IDs. Neither represents
authority to mutate a real directory.
[Retained vectors](../../../python/tests/native_qualification/operation_vectors.py) ·
[Additional control checks](../../../python/tests/native_qualification/ownership_control_probe.py) ·
[Retained digests](M2_3A_MIGRATION_QUALIFICATION.md#exact-private-control-vectors)

## Attachment and native identity

The new standalone probe tested 18 grouped attachment checks on
disposable Btrfs paths, using constrained descriptor-relative opens and
the retained handle and native move helpers. The groups below also use
the independently rerun N01–N15 and native probes where indicated.

| Case | Observed result and preserved facts |
| --- | --- |
| Previously absent, existing empty, existing occupied | Exclusive whole-root publication succeeded only into the absent name. Empty and occupied returned EEXIST. The occupied file bytes and staged locator survived. |
| Competing same-name claimants | Retained N08 used separate processes and store oracles. One no-replace move won on each trial and the other refused. The losing oracle remained Applying with safety/target pins. The new SQL reference rejects a second Space row for the exact native root key. |
| Same-directory alias or ancestor/descendant | The new reference uses native ancestor identities to detect equality and containment, and distinguishes an independent sibling. It has no cross-store concurrent nested provisioning proof. |
| Bind alias and symbolic substitution | Retained native case 29 observed same device and inode through the bind alias, while constrained traversal refused with EXDEV. The new fixture refused the symlink path and retained its target. |
| Parent rename, root relocation, byte-identical replacement or copied marker | A missing original name or changed absolute binding refused. A copied valid marker at the original name did not match the expected Native; both directories and locators survived. |
| Foreign, missing, invalid and mismatched SQL marker | Diagnostic reader refused mismatched IDs/bytes or absence/invalid encoding. The preserved marker and foreign occupied bytes were checked independently of SQL phase. |
| Native claim before SQL progress and sync error | The installed empty ordinary tree contained its exact marker and the pending SQL owner remained. A Python-injected EIO at directory sync did not advance phase; separately rechecked and synced publication admitted only the original identity. N09 separately exercised process death after publication before SQL progress. |
| Confirmed same identity, changed boot/mount, unknown location | Matching read reopened the root and its chain. Substituted boot bytes and changed mount field refused RecoveryRequired. An absent old name returned LocationChanged. Old intent bytes and known stage/target/retained objects remained evidence. This is modeled changed-boot/mount refusal on the same host. |

Remaining admission gates include exact trusted-parent provisioning rules,
descriptor-bound marker type/ownership validation under concurrent
substitution, a complete attachment-intent/SQL adapter, exhaustive
interruption and root/stage overlap tests across stores. A production
owner-aware observer must handle its verified marker without discarding
foreign reserved contents. No arbitrary existing-tree takeover or
automatic native recovery after reboot/remount is qualified. No
physical power-loss or storage-controller guarantee follows from these
process and injection cases.
[Attachment probe](../../../python/tests/native_qualification/attachment_probe.py) ·
[Native matrix](../../../python/tests/native_qualification/native_probe.py) ·
[Recovery matrix](../../../python/tests/restore_qualification/recovery_probe.py)

## Archive reader and migration fencing

The scratch archive reader uses the exact v1 schema and private history
checks, matches repository/header, verifies original request digests and
required CAS closure, and opens SQLite read-only with query-only enabled.
It inspected two exact historical Saves and their requests plus a
pending original request with one unavailable root. Source DB hash
matched byte-for-byte after inspection. It rejected a foreign RepoId and
unknown v1 header. A forced hot rollback journal was refused before
read admission, with both journal and DB bytes unchanged. A separate
test showed mutual v1/v2 reader mismatch refusal. The reader prototype
covers a clean, trusted, lease-drained archived source; it does not
admit general handoff provenance, secondary copies, hot recovery or
uncooperative mutation. No existing reader or store was changed.
[Archive/fence probe](../../../python/tests/native_qualification/v1_archive_probe.py) ·
[Existing v1 checks](../../../python/src/yeokcham/private_store.py)

| Fence scenario | Independent evidence |
| --- | --- |
| Open v1 Store handle with no outstanding SQL connection | After both exclusive leases and mode 0400, the old handle's next call refused `InvalidStore`. The original DB bytes remained exact. |
| Cooperative v1 SQLite connection holding publication and metadata leases | The child held a real connection and both shared leases. The competing fencer got Busy and left mode 0600. |
| Cooperative metadata-only reader | Fencer obtained publication exclusively and was refused by the separate held metadata lease. Mode stayed 0600. |
| Raw SQLite connection open before chmod | Independent child committed `user_version=19` after mode became 0400 on a separate probe DB. A new read-only connection confirmed the mutation. |
| Raw writable descriptor open before chmod | `pwrite` still succeeded through the original descriptor on the separate 0400 copy. The test wrote back the same byte, so the header change was attributable to the SQLite child. |
| Uncooperative same-user process | Holds no participating lease. These raw witnesses show why chmod and advisory locks alone cannot establish exclusion for it. Keep it outside the trust contract; uncertainty blocks handoff. |

The earlier independent scratch handoff was rerun with its lost activation
response, competing token, stale locator and process interruption cases.
Its verified-copy and inert-role results remain useful. Mode 0400 alone
is insufficient. General migration still requires both drained leases
spanning the verified source/copy inventory, synced durable retirement,
exact destination activation, and original-key recovery on uncertainty.
The source and destination path/marker identities must be checked
independently. Replacing a stale locator safely, handling ambiguous
flush/ownership crashes, and durable admission after reboot remain open.
Migration stays blocked independently of fresh-v2.
[Prior migration findings](M2_3A_MIGRATION_QUALIFICATION.md#proposed-single-authority-sequence) ·
[Linux open file descriptions](https://man7.org/linux/man-pages/man2/open.2.html) ·
[Linux flock](https://man7.org/linux/man-pages/man2/flock.2.html)

## Reproduction and results

Actual host was Linux kernel `7.2.15-1-omarchy` x86-64, noatime local
Btrfs, CPython 3.14.8 and the exact admitted SQLite 3.54.0 build. Use fresh
disposable paths on the qualified Btrfs and a separate tmpfs build directory.
Set `TEST_PYTHON` to the qualified Python with the existing test extra.
Commands ran against external fixtures. Reference counts are separate
from the main regression suite.

```bash
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
cc -O2 -Wall -Wextra -Werror -shared -fPIC python/tests/native_qualification/probe_linux.c -o "$SCRATCH/native.so"
cc -O2 -Wall -Wextra -Werror python/tests/native_qualification/operation_handle_probe.c -o "$SCRATCH/handle"
q=python/tests/native_qualification
"$TEST_PYTHON" -B "$q/operation_vectors.py"
"$TEST_PYTHON" -B "$q/ownership_control_probe.py"
"$TEST_PYTHON" -B "$q/fresh_v2_probe.py" "$BTRFS_FIXTURES"
"$TEST_PYTHON" -B "$q/v1_archive_probe.py" "$BTRFS_FIXTURES"
"$TEST_PYTHON" -B "$q/operation_sql_probe.py" "$BTRFS_FIXTURES"
"$TEST_PYTHON" -B "$q/attachment_probe.py" "$SCRATCH/native.so" "$SCRATCH/handle" "$BTRFS_FIXTURES"
"$TEST_PYTHON" -B "$q/native_probe.py" "$SCRATCH/native.so" "$BTRFS_FIXTURES" "$SCRATCH"
"$TEST_PYTHON" -B python/tests/restore_qualification/recovery_probe.py "$SCRATCH/native.so" "$BTRFS_FIXTURES" "$SCRATCH"
HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp" "$TEST_PYTHON" -m pytest python/tests \
  -p no:cacheprovider --basetemp="$BTRFS_FIXTURES/regression" \
  --hypothesis-show-statistics --junitxml="$SCRATCH/regression.xml"
ruff check --no-cache "$q"/{fresh_v2_probe,v1_archive_probe,ownership_control_probe,attachment_probe}.py
ruff format --check --no-cache "$q"/{fresh_v2_probe,v1_archive_probe,ownership_control_probe,attachment_probe}.py
python3 -B tools/check_doc_links.py
git diff --check
git diff --cached --check
```

The main suite passed **574 tests in 166.73 seconds**, zero failures,
errors or skips. Hypothesis recorded **545 passing examples over 16
properties**. All **30 retained native cases and 15 N01–N15 reference
groups** passed on this host. SQL probes check exact schemas, integrity,
foreign keys and row ownership as applicable. No N01–N15 case exercised
an actual v2 executor. The existing M2.0 copy-out diagnosis still applies
and the OCaml defect remains unfixed.
[Historical diagnosis](M2_0_COPYOUT_DIAGNOSIS.md)

## Preservation and next gate

Starting and ending HEAD were `6b62b74dae4eccf0695725c9b5fb9aa614da39e9`.
The two pre-existing unstaged edits, M2.3A's migration qualification
report and operation SQL probe, retained their original bytes and modes.
The entire original Git index and all 586 pre-existing file hashes and
modes matched. This assignment added two Markdown documents, four
standalone Python reference probes and one scratch DDL file. All new
artifacts are unstaged. No production modules, live stores, or
historical fixtures were edited.

The smallest M2.3B task suitable for separate owner authorization is
test-first detached-v2 metadata only. Begin with exact format/profile and
negative reader fixtures, bounded query-only inspection, existing
Snapshot closure publication, exact Save/request atomicity and lost
response behavior. Add detached draft decoder, same-Space history
binding, typed replay/stale/close and independent process tests. Keep
native attachment, executable Plan/operation tables and migration
unavailable until their separate contracts qualify. Do not replace the
installed executable or reuse v1 paths. A later attachment/bound-store
qualification should demonstrate exact field/owner SQL enforcement,
native marker and ancestry checks and all relevant fault cases. A
migration gate additionally needs the complete handoff-reader and
fencing protocol. No findings here authorize M2.3B or M2.3C.
