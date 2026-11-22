# M2.3B.25 Recovery after a partial move

Fresh `attached-restore-partial-recovery-v1` stores can replace a paused **Restore safety State** generation before Materialized. Both **Keep current files** and **Restore safety State** remain available under the original restore key and Space owner.

1. Use the current pause serial. If an interrupted move left the attempt at a recorded Recovery step, call `pause_recovery` first with that step's serial and use the returned pause serial. A failed move or Safety materialization can already supply a usable pause.
2. Call `prepare_recovery` for **Keep current files** or `prepare_restore_safety` for **Restore safety State**. The draft pins current work, the original private stage, and the inventory of every earlier numbered stage with a durable publication. The writer accounts for the acknowledged moves and checks the next slot if a process died before acknowledgment. It verifies the native identities of displaced subtrees and pins their current bytes. A missing original keeps the Space paused.
3. Call `begin_recovery` with the original key, current pause serial, and a `RecoveryConfirmation` carrying the exact Operation ID, generation, digest, and nonce. The digest includes the earlier numbered inventories. The writer checks them against the live filesystem before admitting the new generation in one SQLite transaction. A stale draft can be set aside using `pause_recovery` and prepared at the returned serial. An exact retry returns the historical draft or confirmation.
4. Continue the confirmed choice with the existing transitions. A Safety move rechecks earlier numbered stages before changing the live tree. Materialized, Switched and Done also check them. Completed ownership includes the prior stage pins, and Done releases the Space in the terminal transaction. Use `read_recovery_tree(..., retained_generation=n)` to inspect the pinned inventory of a specific earlier stage.

The profile is qualified on the existing Linux x86-64 Btrfs reference host. Store formats from earlier milestones have no implicit upgrade path. After Materialized, the operation permits metadata recovery only.

[Partial Recovery API](../../../python/src/yeokcham/restore_partial_recovery_store.py) · [Numbered stage verification](../../../python/src/yeokcham/restore_numbered_retention.py) · [Operation contract](M2_3A_OPERATION_CONTRACT.md#durable-state-and-ownership)

## Qualification

All nine focused cases passed. They cover both recovery choices through Done after two attempts displace files, exact confirmation, changed bytes on the same retained inode, a substituted or missing original, direct SQL refusal without the stage record, and process death on both sides of the rename and confirmation commit. A drift check exercises the same earlier stage before a later move and before Done. [Store tests](../../../python/tests/test_restore_partial_recovery_store.py)

The predecessor regression run passed 947 cases. Two observation fixtures exceeded the Unix socket path limit under the initial pytest scratch path. All 54 observation cases passed when rerun with a shorter path, covering both failures. The sdist and wheel built successfully, and the installed wheel passed four end-to-end cases. All 23 predecessor schema hashes matched. Ruff lint and formatting, strict mypy, documentation links, the frozen operation vectors and the ownership probe passed.
