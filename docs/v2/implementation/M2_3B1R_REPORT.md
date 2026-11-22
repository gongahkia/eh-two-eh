# M2.3B.1R detached metadata implementation

**Pending-aware contract: QUALIFIED. Fresh-v2 detached store: PASS.**
The former detached schema's
result FK and nonnull result fields blocked a durable pending Save.
The repair uses one guarded phase transition in the original request,
with a bidirectional exact pending-root relationship. The repaired
profile is distinct from the old scratch marker and version 1.
[Pending contract and SQLite evidence](M2_3B1_PENDING_CONTRACT.md)

## Production boundary

- `detached_schema.py` owns the seven-table fresh detached schema,
  trigger guards and exact schema fingerprint. Its DDL bytes equal
  the independently qualified scratch schema.
- `detached_store.py` owns initialization and version admission,
  `workspace` and `register_workspace`, `append_capture`,
  `history`, `read_snapshot`, `inspect_request`, `inspect_roots`,
  `create_draft`, `inspect_draft` and `close_draft`.
  `open(..., read_only=True)` uses SQLite query-only access.
- The adapter reuses the existing request-digest helper, qualified
  object publication/verification, immutable capture identities, lock
  conventions and stable error types. It keeps v1 storage and its
  wiring separate.
- Pending and stale roots remain retained. Completed replays verify
  the physical closure before returning a result, while inspection
  reports logical phase and object availability separately. The
  draft closure row changes neither history nor root protection.
- This profile exposes no working-tree mutation or native owner.
  Metadata admission checks SQLite integrity for the whole database.
  Application history and root inspection return bounded pages.

[Detached schema](../../../python/src/yeokcham/detached_schema.py) ·
[Detached API](../../../python/src/yeokcham/detached_store.py)

## TDD and evidence

RED ran the initial 19-case production contract test file before
production modules existed. Pytest exited 2 during collection with
the expected missing `yeokcham.detached_store` error. The first
GREEN attempt was 17 passing and two failing cases. It exposed the
wrong cross-Space draft refusal type and a malformed stored object
reporting InvalidEncoding instead of IntegrityFailure at the detached
boundary. Fixing those two production behaviors gave 19 passing
cases without relaxing the tests.

Refactoring moved FORMAT verification before opening writable
metadata, restricted rollback-journal admission to private regular
files, made file descriptors private, and sealed a replayed draft
close before acknowledging it. The extended suite tests actual
SQLite COMMIT interruption and errors as well as subprocess exits
around each draft commit. The detached Save digest property generates
short Space histories with repeated and distinct States.

The first extended run had 597 passes and three failures after interrupted SQLite
COMMIT, draft creation, and draft closure. A recovered writer could
open successfully, but its internal query-only connections rejected a
cold rollback journal left by SQLite. The fix preserves strict
sidecar refusal for explicit read-only opens. Query-only connections
on an admitted writer let SQLite evaluate the private rollback journal,
and return RecoveryRequired if SQLite needs to write. The focused
run passed all 26 cases, including the three regressions. The subsequent
full suite passed 600 cases. A final test first reproduced the missing
FORMAT fsync on writable reopen. Writer admission now syncs the exact
validated marker, store directory and parent. The new case passed and
also verified that explicit read-only open did not call fsync.

[Production tests](../../../python/tests/test_detached_store.py) ·
[Raw-SQL and VFS reference](../../../python/tests/native_qualification/pending_reference_probe.py)

## Verification

Host was Linux x86-64 kernel `7.2.15-1-omarchy`, noatime local Btrfs,
CPython 3.14.8 and the exact admitted linked SQLite 3.54.0 build.
Faults used a syscall interposer scoped to exact fixture paths and
test children, extracted from the retained M1b.1 report and compiled
outside the checkout.
The independent SQL oracle inspected real rows, foreign keys and
CAS contents after process exit. There is no physical power-loss
qualification in these results.

From the checkout, point `TEST_PYTHON` at the qualified test interpreter,
`SCRATCH` at an external run directory and `BTRFS_FIXTURES` at a fresh
external Btrfs fixture directory.

```sh
export PYTHONPATH=python/src PYTHONDONTWRITEBYTECODE=1
export HYPOTHESIS_STORAGE_DIRECTORY="$SCRATCH/hyp"
"$TEST_PYTHON" -B python/tests/native_qualification/pending_reference_probe.py "$BTRFS_FIXTURES"
"$TEST_PYTHON" -m pytest -p no:cacheprovider python/tests \
  --basetemp="$BTRFS_FIXTURES/full" --hypothesis-show-statistics \
  --junitxml="$SCRATCH/full.xml"
ruff check --no-cache python/src python/tests
ruff format --check --no-cache python/src python/tests
mypy --strict --cache-dir "$SCRATCH/mypy" python/src
python3 -B tools/check_doc_links.py
git diff --check
git diff --cached --check
```

The reference runs passed 22 structural negative cases and ten
independent process and SQLite fault scenarios. Two real same-key
claimants left one original request. The reference reader detected
both missing and corrupted completed objects. Production tests
recovered Pending roots after actual journal sync interruption,
IOERR and FULL. After a successful COMMIT and lost response, the
original key returned the one committed Save. Draft interruption
left both original Save roots intact, and independent Spaces
continued saving and reading while the first writer was paused.

All nine retained canonical private-control vectors matched. The
additional encoding and scope probe, all 30 retained native cases
and all 15 N01–N15 reference groups passed. The 18 attachment
reference checks and the unchanged scratch-v2 and v1 archive probes
also passed. These remain reference evidence for those profiles.

Isolated sdist and wheel builds succeeded. The installed-wheel smoke
test reopened a real pending request, completed the original key,
created and closed a detached draft, verified read-only inspection,
and checked v1 refusal with unchanged database bytes. Ruff lint and
format passed across 39 Python files. Strict mypy passed across 17
production sources. Documentation links and both Git diff checks
passed.

The final full pytest run passed **601 tests in 281.43 seconds**,
including the 574 retained cases and 27 new cases. It reported zero
failures, errors or skips. Hypothesis passed **553 examples across
17 properties**. The unchanged legacy Python behavior and canonical
identities passed the same regression run.

## Preservation and next gates

Start and end HEAD are `6b62b74dae4eccf0695725c9b5fb9aa614da39e9`.
All 594 pre-existing file hashes and modes match the starting
inventory. The Git index is byte-identical. Prior staged, unstaged
and untracked work was preserved. Exactly six files were added:
these two scoped documents, the detached schema and store modules,
the production test file and the standalone reference probe.
No existing production code, v1 format or digest, accepted content
vector, old report or active store changed.

Persistent attachment remains PARTIAL. Executable restore and
v1-to-v2 migration remain BLOCKED. The next narrow qualification
should prove persistent root attachment with its own native identity
and crash boundaries before introducing operation ownership. The
historical copy-out issue retains its independent gate.
