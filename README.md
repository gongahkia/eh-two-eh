[![](https://github.com/gongahkia/yeokcham/actions/workflows/ci.yml/badge.svg)](https://github.com/gongahkia/yeokcham/actions/workflows/ci.yml)

# `Yeokcham`

<div align="center">
  <img src="./asset/logo/yeokcham.png" width="25%" alt="Solomon logo">
  <p><strong>A model-first, local-first version-control system for small trusted teams.</strong></p>
</div>

## Rationale

[`Git`](https://github.com/git/git) is legendary for a [reason](https://github.com/torvalds).

In a bid to *(attempt to)* learn how to make a [VCS](https://deepsource.com/glossary/version-control-system), I tried to build `Yeokcham` on one simple premise - that the singular `git commit` overly simplifies the varied granular states *'informal submissions of work'* can take in real projects.

Yeokcham keeps work private as you edit. A Save records an exact local version. You can hand that version to another person or agent in a separate working directory, publish selected paths as an immutable revision, and choose which revisions enter the team's accepted history. People can keep working independently while a shared decision is open.

The original design recorded delivery as a separate milestone. The current design records which revisions the team integrated when someone explicitly accepts them. [Product decision D05](docs/PRODUCT_DESIGN.md)

## Using Yeokcham

The experimental Python CLI runs on qualified Linux x86-64 with CPython 3.14.8, the approved SQLite 3.54.0 binaries, local `noatime` Btrfs under `/home`, and tmpfs at `/tmp`. Follow the [installation instructions](docs/INSTALL.md) and the [local quickstart](docs/v2/QUICKSTART.md) to prepare a project.

The [Apple Silicon APFS pilot](docs/INSTALL.md#experimental-macos-apfs-pilot) covers manual private Saves, diffs and restores on a disposable case-sensitive volume.

```sh
yeokcham-v2 init          # record Save 0 in an existing directory
# Edit files, then save the next version.
yeokcham-v2 diff          # inspect unsaved changes
yeokcham-v2 save
yeokcham-v2 diff 0 1
yeokcham-v2 history
yeokcham-v2 restore 0     # preview the restore and retain the displaced work
```

- **Private history and recovery.** Snapshots preserve file bytes, executable bits, symlink targets and empty directories. Use `auto-saves enable` for automatic Saves in a systemd user session, or run `service-run` in the foreground. Use `status` and `diff` to inspect edits, `restore` to recover a whole Save or selected files, and `backup plan` to check coverage before creating an encrypted archive. The managed scan admits up to 10,000 entries and 100 MiB of source data per observation. [Local workflows and encrypted backups](docs/v2/CLI_WORKFLOWS.md)
- **Handoff.** A Save prints an exact reference. Use `attach DIRECTORY --from REFERENCE` to continue in another Space, or `carry` to bring selected private edits into a new checkout of the team's version. Use `private export` and `private receive` to exchange an exact Save between your own offline devices. [Local quickstart](docs/v2/QUICKSTART.md) · [Carry selected edits](docs/v2/CLI_WORKFLOWS.md#carry-selected-private-edits-onto-a-newer-version) · [Private device exchange](docs/v2/CLI_WORKFLOWS.md#continue-private-work-across-two-offline-devices)
- **Collaboration.** Start a team with `team init`, give each publisher its own key, and issue the first `invite`. The shared tree starts empty even when the project already contains private Saves. Peers exchange signed revisions offline or over operator-managed HTTPS. Use `inbox` to resume local signing and review, and `reconcile` when independently accepted histories diverge. Use `clone` with the sender’s independently delivered trust reference to open the team’s version in a fresh checkout. [Collaboration walkthrough](docs/v2/CLI_WORKFLOWS.md) · [Continue from a teammate’s invitation](docs/v2/CLI_WORKFLOWS.md#continue-from-a-teammates-invitation) · [Correct an accepted change](docs/v2/CLI_WORKFLOWS.md#correct-an-accepted-change) · [Join versions accepted independently](docs/v2/CLI_WORKFLOWS.md#join-versions-accepted-independently-while-offline)

For the product rationale, scope and measured results, see the [V2 product RFC](docs/v2/D1_PRODUCT_RFC.md), [definition of done](docs/v2/V2_DEFINITION_OF_DONE.md) and [CLI qualification report](docs/v2/implementation/V2_CLI_ACCEPTANCE_QUALIFICATION.md).

The Linux qualification verified private team setup and recovery across reboots. At the 10,000-file, 100 MiB limit, the latest Automatic Save implementation met the five-second p95 target in two pinned reference runs. With two compilers sharing those cores it measured 6.34 seconds p95. Follow-up trials exercised conflict selection, acceptance retries, distinct signing keys and revocation during offline work. [Recovery qualification](docs/v2/implementation/V2_TEAM_BOOTSTRAP_QUALIFICATION.md) · [Save and conflict results](docs/v2/implementation/V2_AUTOSAVE_AND_CONFLICT_ITERATION.md) · [User scenario coverage](docs/v2/implementation/V2_USER_SCENARIO_COVERAGE.md)

## Archived OCaml version

The last tree with the OCaml client, relay, platform integrations and their build instructions is `63f6c2095e9261d78e4d7bd90265062b33cb8b6a` (archive tag `ocaml-v1-final`). Use that revision to work with existing V1 repositories. Migration of V1 history into Python remains open. [V1 source](https://github.com/gongahkia/yeokcham/tree/63f6c2095e9261d78e4d7bd90265062b33cb8b6a) · [V1 installation and custody](https://github.com/gongahkia/yeokcham/blob/63f6c2095e9261d78e4d7bd90265062b33cb8b6a/docs/INSTALL.md)

```sh
git worktree add --detach ../yeokcham-ocaml 63f6c2095e9261d78e4d7bd90265062b33cb8b6a
```

## Reference

The creation of `Yeokcham` was heavily inspired by [this episode](https://youtu.be/a1LhEkCjERE?si=5eq2WN5h8TpfCfJ7) of [TheStandupPod](https://www.youtube.com/@TheStandupPod) where [Casey](https://github.com/cmuratori) covers the internal VCS tool his company uses.

<div align="center">
  <img width="500" alt="image" src="https://github.com/user-attachments/assets/66515367-31de-4acb-b58b-76a47c707460" />
</div>
