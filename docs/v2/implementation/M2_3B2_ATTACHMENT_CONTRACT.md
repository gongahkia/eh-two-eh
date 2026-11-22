# M2.3B.2 restricted Space attachment contract

A Space owns its history. An attachment binds that existing Space to one native directory. Provisioning starts from a genuinely absent destination and creates an empty ordinary tree with one ownership marker. The initial empty State identifies that image. The existing cursor, Saves, request keys and digests, draft associations, and object roots keep their original values. A historical State match supplies content evidence only. A checked attachment supplies directory ownership evidence only. Restore authority remains separately gated.

This contract freezes the tested wire shapes for reference use and defines the restricted protocol for review. Production store admission and authority checks remain open. [Qualification results](M2_3B2_QUALIFICATION.md) · [Prior attachment proposal](M2_3A1_GATE_CLOSURE.md#future-restricted-attachment-contract) · [Detached contract](M2_3B1_PENDING_CONTRACT.md)

## Authority and native scope

- Use the admitted Linux x86-64, CPython, SQLite and local noatime Btrfs `/home` profile. Require an explicitly supplied RepositoryId, WorkspaceId and one raw destination component under an existing, owner-controlled private parent. Keep the store and its configured staging parent physically disjoint from the destination's scope. Only a new direct child is eligible.
- Resolve `/home` from `/` through the existing system-mount exception. Below `/home`, open one component at a time with `openat2` using `RESOLVE_BENEATH`, `RESOLVE_NO_SYMLINKS` and `RESOLVE_NO_XDEV`. Verify the qualified filesystem, the `/home` subvolume-root inode, device, casefold policy, native `NAME_MAX`, and the absence of reserved/store markers in the ancestor chain. Compare the exact opened chain against the original on reopen. The native binding records the `/home` anchor and every component below it. The system `/` traversal is an admission check.
- Use the descriptor's `statx(AT_EMPTY_PATH, STATX_MNT_ID_UNIQUE)` and `name_to_handle_at(AT_EMPTY_PATH)`. Verify the reported inode and device against `fstat`. Require Btrfs handle type 77 and 20 opaque bytes. Read boot UUID bytes from the kernel boot identity. Root, marker, metadata directory and each bound ancestor must match boot, mount and device scope. Compare opaque handles exactly. Reopen by checked names using fresh descriptors. Unsupported or unavailable proof yields `RecoveryRequired`.
- Physical ancestry checks complement SQL slot uniqueness. Check parent identities against store and staging boundaries, and refuse reserved metadata anywhere in the parent chain. An existing destination, including an empty directory, is an obstruction. Bind aliases, nested mounts and Btrfs subvolume crossings below the anchor refuse. The restricted scope assumes stable, owner-controlled ancestors and cooperative writers. An external rename can move a pinned parent after the last check. In that interval a rename can install under that same native directory at its changed location. Rebinding refuses activation, preserves the installation and reports `ChangedLocation`.
- A reopened proof is same-boot and same-mount only. A changed or unavailable boot or mount leaves the exact durable claim, marker bytes and State references intact. Historical Save and draft reads may proceed through an independently admitted metadata reader. A new location, copied marker or physical relocation requires its own explicitly reviewed recovery protocol.

[M2.1 native binding](M2_1_OBSERVATION_CONTRACT.md#native-binding-and-scope) · [M2.3A native key](M2_3A_OPERATION_CONTRACT.md#private-control-encoding) · [Cross-store ownership](../D4_BLOCKER_RESOLUTION.md#8-cross-store-destination-ownership-contract)

## Canonical controls and marker

Use the M2.3A deterministic CBOR subset and unsigned ranges for the following arrays. `B16`, `B20`, `B32` and `U64be` are exact byte strings. `Native` kinds 0 and 2 denote a regular file and directory. A Binding has one more native key than raw components, all with the same boot/mount/device and distinct handles. Components are 1–255 bytes and exclude dot, dot-dot, NUL, slash and reserved names, with the inherited root-level `.git` restriction. The raw absolute path obeys M2.1's 4,095-byte and 64-component ceilings and the parent-specific `NAME_MAX` check. The initial State is always the canonical empty ordinary tree, `5127fbdb51ff040f99d783f89654bb1f5b3b532806de2d476ba1c80068d99e55`.

```text
Native  = [0, boot_B16, mount_unique_U64be, dev_major_U32, dev_minor_U32,
           kind, 77, opaque_handle_B20]
Binding = [raw_components_below_home, [home_native, component_native, ...]]
Claim   = [12, 1, repository_B32, workspace_B16, token_B16, request_key,
           destination_parent_Binding, raw_destination_component,
           staging_parent_Binding, initial_state_B32]
Seal    = [11, 2, claim_id_B32, root_Native]
Marker  = [10, 2, repository_B32, workspace_B16, token_B16, seal_id_B32]
```

`ClaimId` and `SealId` are SHA-256 of the stated ASCII domain followed by one NUL and the exact canonical encoding. A marker digest is diagnostic. The authoritative comparison uses the complete bytes and physical identity.

| Control | Digest domain | Bounds |
| --- | --- | --- |
| Claim | `yeokcham/space-attachment-claim/v1` | 32,768 stored bytes, exact ten fields, request key 1–128 raw bytes, each Binding at most 16,384 bytes, 1,024 items, depth 8 |
| Seal | `yeokcham/space-attachment-intent/v2` | Exact four fields, directory `Native`, SQL Native projection at most 256 bytes |
| Marker | `yeokcham/space-attachment/v2` | Exact six fields and 105 bytes for version 2, decode ceiling 192 bytes, seven items, depth 2 |

The token is a fresh random 16-byte value from the operating-system random source. It belongs to a distinct attachment-token type, independent of the dedicated original attachment request key and of WorkspaceId, OperationId, SnapshotId, PlanId and public signing identities. The stage slot is the token in 32 lowercase hexadecimal digits under the bound private staging parent. ClaimId commits the location, token, original key and empty State before staging. The Stage Native directory key becomes Root Native after no-replace publication. Its identity is acquired before the marker is created. SealId thus binds the root without a marker reference in its preimage. Persist the metadata directory and marker keys separately alongside the root key, SealId and exact marker bytes in the immutable seal row. Reconstruct that projection from the canonical controls when reading.

The marker lives at `.yeokcham-v2/attachment.cbor`. Use an owner-owned directory of mode 0700 containing this sole entry. Create the marker exclusively as an owner-owned regular file of mode 0400 with link count one. Pin it without following links, then use the regular-only open and compare descriptor evidence, exact bytes, identity and current membership. Verify the root's ownership, directory kind and mode 0700. Reject short, trailing, malformed, noncanonical and unknown-version records, including the earlier version-1 locator. A byte-identical replacement inode and a copied directory both fail the native correspondence. Marker intent, native identities, SQL association and current membership all participate in ownership.

[Wire implementation and vectors](../../../python/tests/native_qualification/persistent_attachment_reference.py) · [Earlier marker reference](../../../python/tests/native_qualification/attachment_probe.py)

## Provisioning and recovery

1. Under the cooperative Space writer lock, admit the exact repository/profile and Space, pin both parents and validate scope and absence. Resolve any existing request using the original Space, token, key and destination arguments. Verify the empty State closure under publication protection. Commit the immutable claim in a short SQL transaction. A committed claim keeps ownership of the name, the stage slot and the initial logical root. A private stage appears only after this COMMIT.
2. Exclusively create the token slot, record the new root native key, and create the metadata directory and marker. Sync the marker, metadata directory, root and staging parent in that order. Verify membership, exact bytes and native keys and commit the seal before exposing the destination. A stage without its committed seal is incomplete as recovery evidence, including a stage whose bytes happened to finish syncing.
3. Recheck exact staging image and bound parents, then install using descriptor-relative `renameat2` with `RENAME_NOREPLACE`. The kernel's destination check is authoritative at this boundary. Cross-store claimants can both retain claims and stages. Only one install wins the same kernel slot. A collision preserves the losing stage and all foreign contents.
4. Verify the installed root and marker against the seal. Re-sync the marker, metadata directory and root, then sync the source staging parent and destination parent. Reopen both parent paths and verify the installed image and the absent stage slot. Confirm the exact claim and seal and append the activation row in one short transaction. Report success after independently reopening the committed authority and rechecking live binding. No filesystem scan belongs inside a long SQLite transaction.
5. The sole recovery authority for ordinary retry is the exact original claim, key, token and evidence, serialized under the same Space lock. Independently classify both slots before doing anything. For an exact installed image with pending SQL, retry may repeat verification and all relevant syncs, then activate the same claim once. For a proven active row and matching binding, read back the original result. A later edit to ordinary working contents belongs to the Space. Its presence after activation does not make it the initial State. Retain incomplete, foreign, changed and unknown evidence for explicitly authorized recovery. There is no cleanup transition.

| Typed outcome | Reopen evidence and permitted handling |
| --- | --- |
| `Missing` | No durable intent for this Space. An eligible fresh request still requires independent absence. |
| `Pending` | Exact claim with both slots absent and no seal, or sealed exact stage with absent destination. An original retry can stage or publish only the corresponding form. |
| `IncompleteStagedRoot` | Exact claim and occupied private stage without a committed seal. Keep the stage and refuse ordinary retry. |
| `InstalledNotActivated` | Stage absent, exact root and marker at the bound destination, empty ordinary tree, no activation. Parent sync completion is unknown from these facts. The original retry must establish it again. |
| `UncertainDurability` | Observed flush error or uncertain commit. Retain original SQL and native evidence. A later observer without the error witness sees `InstalledNotActivated` with durability unknown if that exact physical state is provable. An unresolved SQL journal or native proof may instead require `RecoveryRequired`. |
| `ActiveVerified` | Exact committed activation through the trusted writer and freshly checked native binding. Active observation checks marker ownership independently. |
| `ChangedLocation` | Bound parent no longer matches, or the expected stage/live placements lack the sealed native directory. Preserve evidence and refuse retargeting. |
| `ForeignOrSubstituted` | Wrong root, metadata or marker inode, bytes or kind, unexpected pre-activation ordinary children, or conflicting stage/live occupancy. Preserve both sides. |
| `RecoveryRequired` | Boot/mount mismatch, unavailable native proof, unadmitted SQL, different key or token, or otherwise unresolved classification. Preserve the old proof and allow separately safe historical reads. |

A process may die after the root appears and before either parent has synced or SQL activation has committed. The pre-existing claim and seal establish the intended slot and exact native root, metadata and marker. They establish neither successful sync nor permission to discard the live tree. An inspector can report a known exact installation with unknown durability. Only a checked original retry may repeat the flushes and advance it. The distinction survives process death through the absence of activation, even when the specific error event is no longer known.

## Fresh store profile and compatibility

Choose a distinct fresh-v2 profile if attachment becomes authorized. The reference uses `attached-reference-v1`, SQLite application ID `0x594b5031`, user version 2 and immutable repository profile `attached-reference-v1`. It uses exact FORMAT bytes `b"YEOKCHAM-PY-PRIVATE\n2\nattached-reference-v1\n" + lower_hex(repository) + b"\n"`. Its complete DDL is the detached-pending-v1 DDL with only the repository profile literal changed, plus the three reference attachment tables and immutable-row triggers. The UTF-8 DDL SHA-256 is `5a79fa2c9ffc57bdaebcbd4873130688b9f64eddb9834cbf43b192df7a63e2b4`. The reference runtime matches all 37 `sqlite_schema` objects and the exact FORMAT/header-profile dimensions it implements. Reserve no production format identifier on the strength of fixture admission alone. [Reference DDL and opener](../../../python/tests/native_qualification/persistent_attachment_reference.py)

| SQL association | Required durable relation |
| --- | --- |
| `attachment_claim` | Immutable ClaimId, existing Space, original key, unique token, exact parent and stage Binding encodings, raw leaf, empty State and canonical Claim bytes. Unique Space and unique parent/leaf slot. The claim retains the initial State and named physical evidence through every phase. |
| `attachment_seal` | One immutable row per claim. Unique SealId and unique root Native, metadata Native and marker Native projections. Require exact root/seal/marker correspondence in the adapter. |
| `attachment_active` | At most one immutable row per claim, with composite FK to that claim's exact seal. This row commits the transition after the verified native and sync sequence. |

Use one private SQLite authority, STRICT tables, DELETE rollback journaling, synchronous EXTRA for writers, explicit transactions, foreign keys and recursive triggers. Apply qualified descriptor-bound FORMAT, database/header/sidecar and lease checks before writable admission. Recheck them on reopen. Validate exact schema and canonical projections, SQL integrity, and physical membership. The fixture's path-based connection and application-level hooks are incomplete evidence for that gate. In particular, a process permitted to write arbitrary SQL can append an activation row for a real sealed installation before parent sync. The reference reader then accepts it as active. SQLite rows and native key equality cannot prove the sync event. A production reader requires the admitted trusted-writer boundary and its ordered transition. Direct-SQL privilege is outside that authority model. A distinct admitted metadata-only reader can expose historical Saves and drafts independently of directory status.

An explicit upgrade from detached-pending-v1 would need its own opt-in format handoff, old-writer fence and crash/reopen qualification across SQLite and FORMAT publication. Keep the existing detached profile and its exact reader in place. Provision only independent fresh stores under any future attachment-capable profile. Until the admission and writer gates close, the capability stays unavailable. The detached profile remains independently usable. The historical v1-to-v2 handoff is a separate blocked gate.

The earlier D2 proposal includes attachment changes in the Space-version transition. This candidate gives attachment its own immutable SQL facts and keeps the already qualified Save version and allocation preimage exact. A pending Save therefore retains its existing retry conditions. [D2 authority model](../D2_PYTHON_ARCHITECTURE_RFC.md) · [Pending-aware detached schema](M2_3B1_PENDING_CONTRACT.md)

## Observation of an attached Space

The ordinary M2.1 observer retains its current reserved-path refusals. Use a distinct verified-attached scope internally bound to the admitted repository, exact Space, active claim, seal, canonical marker and pinned filesystem evidence. A caller switch or a matching directory name is insufficient. Authenticate first, then exclude only the checked root `.yeokcham-v2` directory with its sole owned marker. Refuse missing, foreign or replaced metadata, extra internal children and any other reserved component in the included tree. Stable scope still includes ordinary hidden files, raw names, exact regular and symlink bytes, empty directories and executable mode. Preserve M2.1's root `.git` exclusion and its inert `.yeokchamignore` policy.

Revalidate marker bytes, marker stamp, marker and metadata identities, root and ancestry during the two-pass observation and fresh path reopen. Reuse M2.1's ordinary scanner, budgets, content verifier and closure construction. Identical included content yields the same canonical SnapshotId with or without the marker. This is bounded point-in-time evidence subject to M2.1's stability limits. Integration with production manual Save requires the admitted attachment reader, typed refusal and the existing Save transaction semantics. The manual Save and restore-preview entry points continue using the ordinary policy.

[M2.1 scope](M2_1_OBSERVATION_CONTRACT.md) · [Manual Save](../../../python/src/yeokcham/manual_save.py) · [Reference scope checks](../../../python/tests/native_qualification/persistent_attachment_checks.py)
