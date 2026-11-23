# Managed capture on the qualified Linux profile

The fresh `attached-managed-capture-v1` profile runs ordinary attached Saves from a foreground or systemd user supervisor. It adds managed registration, durable pause preferences and the last checked observation. The starting checkout was `9240b36`. Managed capture and supervision landed in `8d0318f` and `c0b4f4e`. Exact inline encoding is `d9dfe6a`. `7818118` verifies and syncs matching canonical objects directly during managed Saves, with create-only publication still used for absent objects. Periodic reconciliation with unavailable hints is covered by `6cc2875`. M4 scoped derivation landed in `20bc76a`. The existing local profile remains the default for CLI commands.

The supervisor starts with a full attached observation. Linux directory events schedule a fresh complete observation after 500 ms of quiet or within five seconds of a sustained burst. A periodic full pass covers lost hints and changes while the service is stopped. Two worker processes serve Spaces in due-time order. A dead worker is replaced, and the next pass reopens the store and uses SQLite recovery. A lock on the selected private runtime directory excludes a second supervisor using that directory.

| User-visible field | Evidence |
| --- | --- |
| Ready | The supervisor opened the configured stores and each registered Space completed its startup check or has a durable pause preference. systemd receives READY=1 from the supervisor. |
| Last Save | The last verified retained capture known to the managed worker, even when later disk state is uncertain. |
| Checked | A complete attached observation passed and its result was recorded. |
| Blocked | The current pass refused or the store was unavailable. The last verified Save stays separately identifiable. |
| Paused | A durable preference suspends scheduled capture. |

The attached observer shares the ordinary Space writer lease with restore through the Save transaction. A pending restore refuses before the scan, and a blocked Space does not reserve another Space's worker. An unchanged pass verifies the retained cursor closure without allocating another Save or Save request. A lost Save response is resolved under its recorded key. An incomplete Save can use a freshly observed matching snapshot. If its pinned input is incomplete and the current working State differs, managed capture reports the condition and retains the pending input. A later ordinary Save may change the Space preimage while the original pending roots remain retained.

## Local usage

Use the admitted interpreter and a separate managed store. Initialize with `yeokcham-v2 --profile managed --store "$store" --repository "$repo" init`, then use the ordinary `attach` command with the same profile. Add the attached Space with `managed-register "$space"`. The same prefix supports `managed-status`, `managed-pause` and `managed-resume`. Manual `save` and M2 operations use the same store API.

Run `service-run` in the foreground. It uses `XDG_RUNTIME_DIR` unless a private runtime directory is supplied through `--runtime-dir`. An additional repository can be specified with `--include-store STORE REPOSITORY`. For a systemd user service, use `Type=notify`, `NotifyAccess=main` and an `ExecStart` invoking the same foreground command with absolute paths. `service-run --once` runs one scheduled pass for each registered Space and exits with the aggregate result.

[Managed capture writer](../../../python/src/yeokcham/managed_capture.py) · [Supervisor](../../../python/src/yeokcham/managed_service.py) · [Architecture contract](../D2_PYTHON_ARCHITECTURE_RFC.md#10-managed-background-capture)

## M4 scoped derivation

The pure projection prepares the exact public State from a previously verified public basis plus explicitly selected retained private paths or deletions. It reads private tree metadata to prove the paths and their captured values, then reads and verifies only the selected content closure. It independently verifies the resulting State through the new trees, selected objects and public resolver.

Tests make unselected private leaf reads fail, compare the exact resulting tree and byte modes, and reject missing selected objects, overlapping selections, an unselected parent-file obstruction and inconsistent deletions. This is a content-only handoff for candidate admission. Durable private correspondence, signed record bytes, authority admission and publication remain M4 gates.

[Scoped projection](../../../python/src/yeokcham/public_projection.py) · [Publication contract](../D2_PYTHON_ARCHITECTURE_RFC.md#62-scoped-publication-and-private-continuation)

## Qualification and open gates

All 1,301 collected cases passed with exact testcase coverage, including 1,280 predecessors and 21 additions. The installed wheel passed 12 cases. The sdist and installed wheel matched all 108 source files, and the 32 predecessor schema files matched the starting checkout. Ruff lint and format, strict mypy, frozen operation vectors, ownership controls and documentation links passed. Checks used the admitted CPython 3.14.8 and SQLite 3.54.0 runtime on noatime Btrfs. Fixtures and receipts are under `/home/gongahkia/yc34`, including `qualification-summary.json`.

Disposable tests covered paused restore exclusion, a blocked Space alongside two successful ones, lost Save responses, worker and supervisor restart, nested native hints, periodic reconciliation without hints, full disk and both reused-object sync boundaries. Actual suspend, queue overflow, hardware power loss and the ten-minute idle budget remain unverified. Early fixtures caught an intentional-pause exit status and the tree reader display bound in a test. The corrections passed the final receipts.

The initial systemd fixture admitted 1,000 files totalling exactly 10 MiB. After the service reported Ready, twelve individual edits produced twelve exact completed history occurrences. Time from file close to durable checked metadata was 22.24 s median and 28.13 s p95 against the proposed 2 s p95 target. The unit's cgroup peak was 97,865,728 bytes. A second timing run exercised the exact small-file inline encoding shortcut. The four follow-up samples recorded 15.94 s median and 16.59 s nearest-rank p95 while regression work was running. That run remained above the two-second target.

A separate instrumented warm Save spent 21.36 of 22.98 seconds in retained object publication. The profile shows 4,009 fsync calls across the pass, accounting for 15.00 seconds in the instrumented run. It is a diagnostic sample. Direct reuse now checks exact canonical bytes and syncs each file and its directory. The four initial samples after that change measured 1.88 s median and 2.01 s nearest-rank p95. After predecessor and wheel tests finished, a 20-edit run on the same corpus measured 1.573 s median and 1.673 s nearest-rank p95, meeting the small-source p95 target in this run. The slowest edit took 3.956 s. Initial readiness took 9.843 s and cgroup peak memory was 97,746,944 bytes. These measurements cover this host and fixture. The ten-minute idle and medium-source budgets remain open.

The existing qualified limits are 8,192 entries and 64 MiB of source bytes. They exclude the roadmap's 10,000-file, 100 MiB fixture. The current attachment binding also refuses after boot or mount identity changes. The observation profile also refuses non-inert ignore rules. Larger observation, rebind policy, actual reboot and macOS/Windows qualification remain open. The first M4 signing and authority decision also remains open. M5–M7 retain their prerequisite evidence gates, including controlled native exchange, counterbalanced evaluation, and archive and review contracts.
