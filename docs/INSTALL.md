# Install the Python CLI

The qualified Linux profile uses Linux x86-64, CPython 3.14.8, and an exact SQLite 3.54.0 build. On the reference Arch Linux host the distribution packages are `python 3.14.8-1` and `sqlite 3.54.0-1`. Use those matching package builds when provisioning a test machine. The guard checks the hashes of both the standard library extension and the loaded SQLite library, its source ID and compile options. The Python package's `>=3.13` floor also covers the content library. [Qualified binary identities](v2/implementation/M2_0_NATIVE_QUALIFICATION.md) · [Runtime checks](../python/src/yeokcham/object_files.py)

The reference kernel was Linux 7.2.15-4-omarchy. Native observation uses Linux filesystem operations including the regular-file-only open flag. Automatic Saves need writable shared memory at `/dev/shm`. Signed exchange and encrypted archives load `libsodium.so.26` and can use a local OpenSSH agent for signing. [Qualification host](v2/implementation/V2_CLI_ACCEPTANCE_QUALIFICATION.md)

Mount local Btrfs at `/home` with `noatime` and tmpfs at `/tmp`. Run as an ordinary user. Put each project in a parent directory you own with mode `0700`, physically separate from your state directory. The default state directory is under `~/.local/state`. Use a disposable project for your first run.

If you set `XDG_STATE_HOME`, use a canonical absolute path under `/home`.

## Install alongside system Python and SQLite

Use the user-local runtime on Arch Linux when the system packages have moved
past the qualified versions. The provisioner needs `cc`, `bsdtar`, GnuPG, `curl`
and the installed Arch Linux keyring. Run from the checkout root as your
regular user.

```sh
qualified_python=$(tools/provision_runtime.sh)
venv="${XDG_DATA_HOME:-$HOME/.local/share}/yeokcham/venv-3.14.8-sqlite-3.54.0"
"$qualified_python" -m venv --symlinks "$venv"
"$venv/bin/python" -m pip install ./python
"$venv/bin/yeokcham-v2" --help
```

For an offline wheel install, replace the `pip install ./python` line with
`"$venv/bin/python" -m pip install --no-index PATH_TO_WHEEL`.

The provisioner downloads the two pinned packages and their detached signatures
from the Arch Linux Archive. It verifies the archive hashes, validates the
signatures against the Arch keyring, and runs Yeokcham's runtime guard before
installing under `${XDG_DATA_HOME:-$HOME/.local/share}/yeokcham/runtime`. If you
already have both `.pkg.tar.zst` files and their `.sig` files in one directory,
pass that directory to `tools/provision_runtime.sh` to provision offline. For
another trusted copy of the Arch keyring, set `YEOKCHAM_ARCH_KEYRING` to its
path. Use a data directory with an absolute path free of whitespace.

A small executable calls the packaged CPython entry point and loads the
qualified SQLite library. The virtual environment links to this executable,
including when systemd invokes its Python directly. The runtime uses other
system libraries such as glibc and OpenSSL. Keep the runtime and virtual
environment paths in place for the login service.

## Install with the qualified system Python

From the checkout root, with the matching system packages installed:

```sh
python3.14 -m venv .venv
. .venv/bin/activate
python -m pip install ./python
yeokcham-v2 --help
```

If you have a Yeokcham wheel, you can install it in that virtual
environment with `python -m pip install --no-index PATH_TO_WHEEL` in place
of the source installation.

Run `yeokcham-v2 doctor` in the directory you intend to manage, or pass its
path explicitly. Use `"$venv/bin/yeokcham-v2"` for the user-local installation.
Doctor checks the interpreter, SQLite, workspace parent, private state path
and mounts without creating a Store. It reports missing Automatic Save and
signing prerequisites separately. Follow the [quickstart](v2/QUICKSTART.md)
through `init`, `save`, comparison and restore to exercise the workspace
contents.

## Verify Automatic Saves after an upgrade

From a managed project, run `yeokcham-v2 auto-saves enable` using the interpreter
you intend to keep at login. To switch to a different virtual environment,
run `auto-saves enable` from the new environment. If the service is running,
the command stops it and starts it with the new interpreter. For an in-place
upgrade at the same path, run `auto-saves disable` before reinstalling and
`auto-saves enable` afterward. After a system upgrade and reboot, log in and
run `yeokcham-v2 doctor` and `yeokcham-v2 auto-saves status` using the same CLI.
Confirm the service is enabled and active. Edit a tracked file and check
`yeokcham-v2 status --recorded` for the resulting Automatic Save.

## Development checks

From the checkout root, run `make setup` to install an editable package and its test, build and development dependencies in `.venv`. Override `PYTHON` for the base interpreter or `VENV` for an existing environment path.

- `make test-portable` exercises encoding, content identities, composition, public path selection, snapshot packets, review policy, terminal output and fixture generation.
- `make test-platform` exercises atomic renames, signing with a disposable OpenSSH agent and archive encryption. Run it on Linux with `libsodium.so.26` or macOS with `brew install libsodium` under the standard Homebrew prefix.
- `make test` runs the full suite on the qualified host. It creates short-lived fixtures on Btrfs under your home directory. The integration fixtures use Git, OpenSSL, OpenSSH tools, a C compiler and Bubblewrap. Install Jujutsu (`jj`) for the comparative handoff cases.
- `make ci` also runs Ruff, strict mypy, documentation and workflow checks, and builds the source distribution and wheel under `python/dist/`. The workflow checks use Ruby.
- GitHub-hosted Linux and macOS CI run the portable tests and install the wheel in a fresh environment. The macOS job also runs the platform primitives and `make test-apfs`. Select the `native` option when dispatching CI from `main` to run the full suite on a self-hosted runner labeled `yeokcham-native` with the qualified Linux runtime above.

## Experimental macOS APFS pilot

The pilot targets Apple Silicon, CPython 3.13 or newer and SQLite 3.37 or newer. `make setup && make test-apfs` creates and detaches a disposable case-sensitive APFS image. The test uses `init`, `save`, `diff`, and `restore` through separate CLI processes and kills a restore immediately after its first file move. It retries the same confirmation and checks the recovered bytes and names.

For an interactive pilot, set `YEOKCHAM_APFS_VOLUME` to the canonical absolute mount point of a writable, local, case-sensitive APFS volume mounted with `nodev` and ownership enabled. Create a private project parent and put the project below it. The default state is `state/yeokcham-v2` on that volume. An `XDG_STATE_HOME` override must be on the same volume and separate from the project parent. Start with `yeokcham-v2 doctor` on a disposable workspace.

The pilot supports ordinary files and directories with NFC UTF-8 names. It verifies exact spellings, including on a volume that can resolve a decomposed name to its composed equivalent. Use the same mount and boot session when reopening a workspace or retrying a restore. Cross-boot recovery, power-loss qualification, Automatic Saves and team workflows are outside the APFS pilot.

For an existing OCaml V1 store, use the [archived build and platform instructions](https://github.com/gongahkia/yeokcham/blob/63f6c2095e9261d78e4d7bd90265062b33cb8b6a/docs/INSTALL.md).
