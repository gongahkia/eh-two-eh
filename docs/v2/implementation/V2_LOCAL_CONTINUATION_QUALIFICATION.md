# Yeokcham V2 local continuation qualification

These checks use disposable repositories, fixture signing keys and Linux/Btrfs.
The ThinkPad stayed running during the guest reboot and separate-peer tests.
The CLI continues to use the same operations for human and scripted use.

## Restore and retention

A two-boot guest fixture killed the writer after it exchanged a tracked file
and synced both parents, before recording the action acknowledgment. On the
next boot, the original confirmation paused with `pair-unverified` and
ordinary rebind remained fenced. The installed target and the displaced
unsaved edit survived. The retention reader independently verified the
baseline, target and sampled working closure, and an exact copy-out of the
acknowledged Save reached Done and replayed. The same fixture killed a
separate adoption after publishing its seal. After remount, the original
request and a Save were refused while the seal, directory entry identity and
private bytes were preserved. [Guest fixture](../../../python/tests/native_qualification/interrupted_boot_probe.py)

In-place restore can exchange edits between active ignore programs with the
same rule file inventory when they preserve the visibility of existing
entries and incoming target paths. It checks the actual rule exchange order and
resamples at a rule move. A fixture interrupted the exchange and resumed with
the original request, preserving ignored bytes and inode. A second fixture
relocated an exclusion between two rule files. Both complete programs hid
the private file, and restore refused the intermediate program that exposed
it. [Ignore qualification](../../../python/tests/test_managed_ignore.py)

Explicit cross-boot in-place recovery after moves, resumption of pending
adoption, changes to which existing paths are visible, and bare-metal
qualification remain open.

## Exact selection and peer exchange

A peer can compose an evolved Topic, a selection based on an older accepted
record, and a current-basis selection. It reconstructs the exact signed
dependency graph and verifies the result independently on receipt. Governed
composition uses the current exact review cut. Every contributing author
reachable through unaccepted ancestry must be covered by the selected authors
so the existing principal exclusion applies to the entire contribution. The
fixture verifies refusal of an unlisted contributor and keeps an unrelated
candidate out of the offer. Single evolved selection acceptance and reviewed
compositions that require additional contributor principals remain open.
[Evolved selection fixture](../../../python/tests/test_reference_evolved_selection.py)

Incremental exchange now addresses both controls and State objects. A Linux
guest with its own Btrfs store received two checkpoints from the host over
HTTPS. The first verified two controls and six objects. The successor
requested two new controls and three new objects. Retries requested only the
checkpoint. The wrong root pin was refused before any dependent transfers,
and exact detached checkout omitted the source's private file. The regular
suite independently exercised v1 inline framing, tampered controls, portable
review cuts and original-key replay. This establishes host-to-guest
interoperability with the reference build. Broader deployment and a public
control registry remain open.
[Incremental format and commands](REFERENCE_INCREMENTAL_GOVERNED_CLONE.md)

## Save and archive

Attached Save syncs every used immutable file and makes a directory durability
barrier before the SQLite completion. It publishes the inventory of the
verified native observation and reopens the retained State closure for a fresh
verification. Raw object access for that closure still checks type, owner,
size, digest, encoding and content relationships. The reused-file and
directory interruption fixtures preserve the previous Save and replay the
same Pending request. [Save qualification](../../../python/tests/test_managed_capture.py)

The managed service acknowledged twelve edits to a warm Space with 10,000
distinct files and 100 MiB of source. Each receipt matched an independently
computed State. The median was 4.03 s and nearest-rank p95 was 5.04 s in the
run pinned to one performance core. This run missed the five-second p95
target by 0.04 s. Cold first capture was outside the timed series.
In a separate sequential run with the same affinity, the starting build
recorded 6.71 s median and 11.50 s p95. The final build recorded 4.22 s
median and 5.64 s p95. Both runs verified all twelve expected States.
A third run while legacy checks were active recorded 4.33 s median and
7.77 s p95. The five-second target remains open across repeated runs.

The encrypted archive installer accepts the governed store's private Save
projection. It preserves original completed and Pending requests whose
States are already covered by the signed archive, including stale requests.
It refuses installation when Pending needs an uncovered State. Recovery
installs a fresh detached history. Protected production key provisioning,
pending work outside covered States, installation of the full repository,
and safe reclamation remain open.
[Archive fixture](../../../python/tests/test_archive_workflow.py)

A separate Linux guest received only the encrypted artifact, fixture recovery
key and receipt pins. It recovered both Save occurrences and replayed the
original covered Pending request against the installed detached store. The
guest had no source repository or signing private key.

## CLI evaluation and V1

The matched Yeokcham, Git and Jujutsu tests use both a configuration edit
and a small Python CLI change. The compatible pair produced the same exact
result in all three systems. Conflict inspection preserved the selected
revision, and private changes stayed in their workspaces. The same run
checked exact handoff after one of three participants stopped. The Yeokcham
composition fixture also interrupted the coordinator immediately before and
after commit. Two runs each passed 18 tests with Git 2.56.0 and Jujutsu 0.45.1.
Repeated operator trials and end-to-end measurements on representative
repositories remain open. [Matched comparison](../../../python/tests/test_git_handoff_baseline.py)

The OCaml readlink stub now roots the destination and obtains the source
pointer only after allocating. The historical stub failed the allocator
fixture. The repaired stub returned all 50,000 exact symlink targets. The
same regression is in the V1 native test suite.
[Native regression](https://github.com/gongahkia/yeokcham/blob/63f6c2095e9261d78e4d7bd90265062b33cb8b6a/test/test_snapshot_materialize.ml)

The rebuilt native materialisation suite passed all four cases. The
eight tests for the historical benchmark runner also passed, including
linear and branching copy-out with interrupted sampling and exact replay.

## Regression audit

The Python collection contained 1,394 tests. The regression audit matched
each node ID to a passing receipt across ten groups, including reruns of
the groups affected by changes during the first pass. Ruff lint and format,
strict mypy, and documentation link checks passed.

The legacy Dune suite passed from the disposable checkout with OCaml 5.5.0.
The first legacy run lacked Git metadata for the benchmark runner.
Re-running with the local Git checkout qualified the benchmark and the
remaining Dune aliases. OCamlformat 0.29.0 passed for the changed test.
