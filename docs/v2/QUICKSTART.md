# Use Yeokcham V2 locally

Use the [qualified Linux x86-64 runtime](implementation/M2_0_NATIVE_QUALIFICATION.md)
with CPython 3.14.8, the admitted SQLite 3.54.0 binaries, and a local
`noatime` Btrfs mount under `/home`. The project's parent must be yours with
mode `0700`. Keep that parent separate from `XDG_STATE_HOME` (normally
`~/.local/state`). Start with an existing directory free of other VCS metadata.

From the source checkout, run the qualified Python in a virtual environment.

```sh
python3.14 -m venv "$HOME/.local/yeokcham-v2-env"
. "$HOME/.local/yeokcham-v2-env/bin/activate"
python -m pip install -e ./python
yeokcham-v2 --help
```

Try a disposable project before adopting your own.
For an existing Git project, follow the
[side-by-side Git trial](CLI_WORKFLOWS.md#try-yeokcham-on-an-existing-git-project).

```sh
mkdir -m 700 "$HOME/yeokcham-projects"
mkdir "$HOME/yeokcham-projects/demo"
cd "$HOME/yeokcham-projects/demo"
printf 'first version\n' > note.txt
yeokcham-v2 doctor                         # check the runtime and paths
yeokcham-v2 init                           # Save 0
printf 'second version\n' > note.txt
yeokcham-v2 status                         # reports unsaved changes
yeokcham-v2 diff                           # compare working files with Save 0
yeokcham-v2 save                           # Save 1
yeokcham-v2 status
yeokcham-v2 history
yeokcham-v2 diff 0 1
yeokcham-v2 restore 0                      # preview and preserve working State
```

Read the paths in the restore preview, then run the confirmation command it
prints if you want to apply it. You can leave the preview and keep editing
and saving. If the workspace changes, run the preview again before restoring.

To recover only particular files, preview `yeokcham-v2 restore 0 --path note.txt`
and run the confirmation command it prints. Repeat `--path` to select more
files. Paths are relative to the project root. A scoped restore copies the
selected historical files into the working directory and leaves the current
Save and other working changes in place.

`status`, `history`, `diff`, and `restore` also work from a child
directory. Use `--space ID` to explicitly choose another Space in the same
repository. See `space-list` for IDs. On a systemd user session, run `yeokcham-v2 auto-saves enable` once in the project. It starts the supervisor now and at future logins for all registered Spaces in this repository. Check it with `yeokcham-v2 auto-saves status` and stop it with `yeokcham-v2 auto-saves disable`.

After installing in a different virtual environment, run the new executable's
`auto-saves enable` in the project. It stops the current supervisor, replaces
the unit and waits for the new supervisor to finish its initial check. Rerun
the command if the switch is interrupted. For an in-place upgrade at the same
path, stop Automatic Saves with `auto-saves disable` before reinstalling and
run `auto-saves enable` afterward.

To find earlier work without a Save number, use `history --path note.txt`.
Name a milestone with `label before-review 1` and look it up later with
`label before-review`. [Finding a private Save](CLI_WORKFLOWS.md#find-a-private-save-by-path-or-label)

Starting `service-run` in a second
terminal enables automatic private Saves for registered Spaces in this
repository. It uses `XDG_RUNTIME_DIR` unless you specify `--runtime-dir`.
It prints one JSON event per line. Wait for `Ready` and look for `last_save`
in subsequent `Checked` events. Run `status` or `history` in your project for
a readable summary. Press Ctrl-C to stop the watcher after its current
check. Restart it to check for work changed while it was stopped.

`status` shows when the last automatic check ran and which private Save
it matched. It also shows the login service state when systemd can verify
it. The last check comes from the Store and may be older than your working
edits. Look for the separate working-files line. If it reports changes or
an unchecked workspace, inspect the reason before relying on a Save to
carry those edits. Run `save` when you need a durable receipt now.

For generated build output, add a rule to the project's `.yeokchamignore`.
For example, `/generated/` excludes that root-level directory and its contents.
Check an existing output path with `yeokcham-v2 ignore-explain generated/build.log`.
Ignored files stay on disk and are outside future Saves. Verify a new rule
with `diff` before relying on it.

To hand off work, give the next person or agent the **Reference** printed by
`save` or `history`, a starting directory, and the `XDG_STATE_HOME` value
if you set one. With access to the same local Store, they can run
`yeokcham-v2 diff REFERENCE` to compare it with its exact starting point,
then `yeokcham-v2 attach ../next --from REFERENCE` to work in a separate
directory. The new Space starts from the Save you handed off. Any later
work in your directory stays there. To move a private Save to a device you
own, follow [private exchange across offline devices](CLI_WORKFLOWS.md#continue-private-work-across-two-offline-devices).
Add `--progress` to `attach` to see verification and checkout phases for a
large Save.
To share selected changes with a teammate, follow the
[two-peer setup, sharing and review walkthrough](CLI_WORKFLOWS.md#set-up-the-first-two-peers).

Use `--json` for versioned results and exact references in scripts. Keep
the original `--key` on retries of `save`, restore preview and confirmation,
and other operations that accept a request key. Details on the
[CLI contract and encrypted backups](CLI_WORKFLOWS.md).
