# Install the Python CLI

The filesystem commands use Linux x86-64, CPython 3.14.8, and an exact SQLite 3.54.0 build. On the reference Arch Linux host the distribution packages are `python 3.14.8-1` and `sqlite 3.54.0-1`. Use those matching package builds when provisioning a test machine. The guard checks the hashes of both the standard library extension and the loaded SQLite library, its source ID and compile options. The Python package's `>=3.13` floor also covers the content library. [Qualified binary identities](v2/implementation/M2_0_NATIVE_QUALIFICATION.md) · [Runtime checks](../python/src/yeokcham/object_files.py)

The reference kernel was Linux 7.2.15-4-omarchy. Native observation uses Linux filesystem operations including the regular-file-only open flag. Automatic Saves need writable shared memory at `/dev/shm`. Signed exchange and encrypted archives load `libsodium.so.26` and can use a local OpenSSH agent for signing. [Qualification host](v2/implementation/V2_CLI_ACCEPTANCE_QUALIFICATION.md)

Mount local Btrfs at `/home` with `noatime` and tmpfs at `/tmp`. Run as an ordinary user. Put each project in a parent directory you own with mode `0700`, physically separate from your state directory. The default state directory is under `~/.local/state`. Use a disposable project for your first run.

From the checkout root, with the matching system Python:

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
path explicitly. It checks the interpreter, SQLite, workspace parent,
private state path and mounts without creating a Store. Run it again after
a system upgrade if the CLI reports an unsupported runtime. It reports
missing Automatic Save and signing prerequisites separately. Follow the
[quickstart](v2/QUICKSTART.md) through `init`, `save`, comparison and restore
to exercise the workspace contents.

## Development checks

From the checkout root, run `make setup` to install an editable package and its test, build and development dependencies in `.venv`. Override `PYTHON` for the base interpreter or `VENV` for an existing environment path.

- `make test-portable` exercises encoding, content identities, composition, public path selection, snapshot packets, review policy, terminal output and fixture generation on a hosted Linux runner.
- `make test` runs the full suite on the qualified host. It creates short-lived fixtures on Btrfs under your home directory. The integration fixtures use Git, OpenSSL, OpenSSH tools, a C compiler and Bubblewrap. Install Jujutsu (`jj`) for the comparative handoff cases.
- `make ci` also runs Ruff, strict mypy, documentation and workflow checks, and builds the source distribution and wheel under `python/dist/`. The workflow checks use Ruby.
- GitHub-hosted CI runs the portable tests and installs the wheel in a fresh environment. Once a self-hosted runner labeled `yeokcham-native` has the qualified runtime above, select the `native` option when dispatching CI from `main` to run the full suite there.

For an existing OCaml V1 store, use the [archived build and platform instructions](https://github.com/gongahkia/yeokcham/blob/63f6c2095e9261d78e4d7bd90265062b33cb8b6a/docs/INSTALL.md).
