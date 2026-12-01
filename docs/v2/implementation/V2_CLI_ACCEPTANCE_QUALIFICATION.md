# Yeokcham V2 CLI acceptance qualification

Candidate `fa4e409abc3b483134a97058b714c5a1547fb43a`, measured on Linux
x86-64 `7.2.15-4-omarchy`, Intel Core i7-1355U, glibc 2.44, CPython
3.14.8 and the admitted SQLite 3.54.0 binaries. Native tests used disposable
directories on the local `noatime` Btrfs mount or fresh Btrfs guest disks.
The host stayed running throughout.
[Fixed acceptance criteria](../V2_DEFINITION_OF_DONE.md)

Subsequent qualification on the same Linux profile exercised two-key team setup, recovery across boots and the warm Save latency gate. [Later candidate results](V2_TEAM_BOOTSTRAP_QUALIFICATION.md)

## CLI and handoff

- Installed from a clean Git tree into a fresh virtual environment and ran
  the Quickstart through Save, status, history, text diff and restore preview
  from a child directory at 80 columns with color disabled. The preview
  preserved the live file and returned its retained working State and exact
  confirmation. A separate colorless 80-column pseudo-terminal run copied
  the generated confirmation and checked the restored bytes.
  [Quickstart](../QUICKSTART.md)
- Ran the same commands with closed stdin and checked versioned success,
  usage errors, restore confirmation and keyed replay. A copied workspace
  marker was refused. Text changes rendered as unified diffs and binary
  changes kept their exact identities.
- Killed a sender after a durable Save and subsequent private edits.
  The successor checked the exact starting point and continued that Save in
  a separate managed Space. Each participant retained their own work.
  [CLI fixture](../../../python/tests/test_contextual_cli.py)

## Sharing and recovery

- An independently provisioned working directory cloned signed governed
  history under pinned authority and policy. An incorrect policy was
  refused before checkout. Offline candidate exchange exercised exact
  acceptance, conflicting text and binary paths, and interrupted
  composition replay. Only the selected work appeared in the accepted State.
  [Governed clone](../../../python/tests/test_governed_exchange.py)
  · [Composition fixture](../../../python/tests/test_reference_composition.py)
- Verified backup replay after the publisher was killed between artifact
  publication and receipt completion. A different manifest was refused.
  A governed archive required its separately pinned peer checkpoint to
  recover accepted history alongside private Saves.
  [Archive CLI fixture](../../../python/tests/test_cli_backup.py)
- The fresh guest received the encrypted artifacts, separate recovery keys
  and independently recorded pins. It received no source store or signing
  private key. Repeated recovery and attachment reproduced the original
  managed Save and the working State displaced by a completed restore.
  Another test recovered an earlier Save from the nonlinear archive.
  [Fresh-guest probe](../../../python/tests/native_qualification/cli_archive_probe.py)
- Four guest boots exercised interrupted Applying and a later Safety
  generation, then completed explicit Keep current. Three guest boots
  exercised stage quarantine, interrupted purge and exact purge replay.
  On the host, the CLI refused purge without explicit workspace quiescence
  confirmation. Recovery of the retained working State still worked after
  the native stage was purged.
  [Reboot probe](../../../python/tests/native_qualification/interrupted_boot_probe.py)
  · [Stage retirement fixture](../../../python/tests/test_restore_stage_retirement.py)

## Automatic Save latency

The fixed warm fixture used 10,000 distinct files totaling 100 MiB. The
twelve samples measured from file close to the matching durable automatic
Save, including debounce. The fixture independently computed each expected
State and checked all twelve receipts. Median was **2.97 s** and
nearest-rank p95 was **3.42 s** against the **5.00 s** threshold.
[Benchmark](../../../python/tests/native_qualification/managed_save_latency.py)

```jsonl
{"python": "3.14.8", "sqlite": "3.54.0", "mount": "btrfs rw,noatime,compress=zstd:3,ssd,discard=async,space_cache=v2,subvolid=259,subvol=/@home", "files": 10000, "bytes": 104857600, "trials": 12}
{"save": 1, "seconds": 2.8948271500048577, "state": "05e11ad20f69a66563c91b03736debfc097bdbb97e02c8025979d676859ea401"}
{"save": 2, "seconds": 3.40420579900092, "state": "b2ccca654619415694b8516d454566d443a6734f72c38308749bf46df5486e63"}
{"save": 3, "seconds": 3.04165209599887, "state": "ee1aaca343f342794d9731d0834c7642bc5510e99d7f5fb005985b31c6e4452b"}
{"save": 4, "seconds": 3.015656225994462, "state": "c43eaca8e40a05fdb4508244e8c9c264311d3ea40c03adb1a52962d8921fd8c6"}
{"save": 5, "seconds": 3.04723361699871, "state": "ddf3edc56d4a72971b1b0d63a7a7ed76fb9371fd053a83d2ca47085a6792907e"}
{"save": 6, "seconds": 3.4180231700011063, "state": "8e932b4ae785f099a27047adbf8655be3e39e5b82db8fa35ef559070d856d5d9"}
{"save": 7, "seconds": 2.942732331001025, "state": "dff6f5e8f7a4cc483c311d0e9840c88aab1fa9b0e8110e4493a9ff82de77f4f9"}
{"save": 8, "seconds": 2.9942689259987674, "state": "7f3ccd3b0c25287d39660af0c9aa36f8bb4333185980f093766c9e8e139b3edd"}
{"save": 9, "seconds": 2.8917884600014077, "state": "b4d6f68ab49bfbcab7cb15c2ec5d06f231c5e07a515979cc568ff0a0a44fbfd8"}
{"save": 10, "seconds": 2.384675541004981, "state": "9dcbf1e41751cfee2d09feeca5425efd668ae923e301c271b23245c6417d5c10"}
{"save": 11, "seconds": 2.4842737110011512, "state": "4e840b84a5f4293777896a4b5c8994870a5a10f9b432743a39a36a7a1f269237"}
{"save": 12, "seconds": 2.563170635003189, "state": "3c78c86e540a10931c1bfdee9374c8316cc2ddf8efc93b29765c5b75e8e917e7"}
{"median_seconds": 2.9685006284998963, "p95_seconds": 3.4180231700011063, "target_seconds": 5.0, "passed": true}
```

## Regression audit

The Python suite collected 1,415 tests. The audit matched all 1,415 results
across twelve groups, with zero duplicates, failures, errors or skips.
Ruff lint and format, strict mypy, and documentation link checks passed.

## Live collaboration and independent usability

The owner completed a guided live trial on the same CLI source as the tested
candidate. Two headless participants cloned into separate Spaces and offered
signed revisions that changed the same text and binary files. The operator
published a note from a Save, previewed both overlapping revisions, recorded
an approval for Alpha and accepted it. The accepted record advanced only
after the explicit acceptance command.

Readback matched the accepted State to Alpha's preview and confirmed that
both worker variants and all three private files survived. It also verified
that the operator's published revision contained only the note change and
that the accepted State still contained the original note.

The terminal showed the conflicting filenames in hex and required a Python
command to write signing bytes from the preview before acceptance. These
were observed during the guided session.

The owner also ran the local Quickstart sequence in a disposable project,
including source installation, the first two Saves, and status, history,
diff, and restore preview from a child directory. Their terminal output
showed the expected one-file diff and the working State retained by the
preview. They requested a current-Save flag, color, width-aware layouts
and clearer presentation of repeated blocks.

Whole-history backup installation covers the linear private Save projection
and matching governed checkpoints. The CLI recovers individual exact Saves
and retained working States from nonlinear history and interrupted native
work. Native continuation remains bound to the originating volume.
[CLI workflow contract](../CLI_WORKFLOWS.md)
