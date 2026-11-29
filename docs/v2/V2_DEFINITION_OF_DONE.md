# Yeokcham V2 definition of done

The first complete V2 is a Linux x86-64 VCS for ordinary project directories on
qualified local Btrfs. It saves privately while people work, keeps alternatives
available, and lets people decide later what to restore or share. A person can
use the entire workflow alone. People and agents use the same commands and
operate on the same exact history.

1. **Reproducible start.** From a clean checkout on Linux with local `noatime`
   Btrfs, use the documented Python 3.14.8 and SQLite 3.54.0 runtime, including the
   approved native binary identities. Start with an existing project directory
   and reach a durable private Save using the one-page guide and built-in help.
2. **Everyday CLI.** From the workspace or a child directory, inspect status and
   history, compare exact Saves, and preview and confirm restoration. An explicit
   Space can override the default within the same repository. Status distinguishes
   durable history, outstanding work, accepted revisions and recovery blocks.
   Show text changes as a readable diff and binary changes by exact identity.
   Before a restore, show affected paths and identify the retained working
   State that preserves the displaced work. Qualify the guide with one
   newcomer at 80 columns with color disabled. They must complete a Save, a
   comparison, and a restore
   preview using the CLI help and guide alone.
3. **Scripts and handoff.** The same commands provide versioned JSON, stable
   outcomes, exact immutable identifiers and explicit choices under closed stdin.
   Repeating a keyed request cannot create duplicate work. A successor takes a
   compact reference from a Save, inspects its exact difference from the starting
   point, and continues in a separate Space. In the fixture, the original process
   is killed after acknowledging a durable Save and writing further private
   changes. Those later changes and the original Space must survive the handoff.
4. **Sharing.** Two independently provisioned peers pin repository authority and
   verify signed exchange. Exercise offline work, reconnect and replay. One person
   and two headless participants use separate Spaces to inspect overlapping text
   and binary changes, accept only selected revisions, and preserve unselected
   and private work. Peer setup uses the same CLI for both kinds of participant.
5. **Recovery.** Qualify interruption during Save, restore and exchange in
   disposable repositories. Exercise interrupted native restore through a guest
   reboot. Recover an encrypted repository backup on a fresh Linux/Btrfs guest
   using the documented CLI and independent recovery material. Purge displaced
   native files only after explicit confirmation, verified archive coverage and
   workspace quiescence. Earlier work remains recoverable from that archive.
6. **Automatic Save latency.** On the Linux x86-64 reference host with local
   `noatime` Btrfs and the runtime from item 1, warm a Space of 10,000 distinct
   files totaling 100 MiB. After the watcher reports Ready, make twelve isolated
   one-file edits, waiting for each durable receipt before the next edit. Measure
   from completion of the stable file write to the durable matching Save. Include
   debounce. Verify each receipt against an independently computed State. The
   nearest-rank p95 of the twelve samples must be at most 5.0 seconds. Retain the
   host and mount profile, raw timings, and State checks with the result.

Record the checks and their results against a single commit before declaring V2
done. Keep packaging, V1 migration, other platforms, hosted accounts, hardware
signer deployment, and additional comparative benchmarks in the backlog.
