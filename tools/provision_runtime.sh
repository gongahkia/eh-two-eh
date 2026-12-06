#!/usr/bin/env bash
set -euo pipefail

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

if (( $# > 1 )); then
    fail 'Usage: tools/provision_runtime.sh [ARCH_PACKAGE_DIRECTORY]'
fi
if [[ $(uname -s) != Linux || $(uname -m) != x86_64 ]] || (( EUID == 0 )); then
    fail 'Run the provisioner on Linux x86-64 as an ordinary user.'
fi

source_tree=$(realpath -- "$(dirname -- "$0")/../python/src")
parent=$(realpath -m -- "${XDG_DATA_HOME:-$HOME/.local/share}/yeokcham/runtime")
runtime="$parent/cpython-3.14.8-sqlite-3.54.0"
case "$runtime" in
    *[[:space:]]*) fail 'The runtime path must have no whitespace for /proc SQLite mapping checks.' ;;
esac

check_runtime() {
    "$1/usr/bin/python3.14" -IB -c '
import sys
sys.path.insert(0, sys.argv[1])
from yeokcham.object_files import check_runtime_build
check_runtime_build()
' "$source_tree"
}

if [[ -e $runtime || -L $runtime ]]; then
    check_runtime "$runtime"
    printf '%s\n' "$runtime/usr/bin/python3.14"
    exit
fi

umask 077
mkdir -p -- "$parent"
scratch=$(mktemp -d -- "$parent/.provision.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
trap 'exit 1' HUP INT TERM
stage="$scratch/runtime"
mkdir -p -- "$stage/usr/bin" "$scratch/keys"

keyring=${YEOKCHAM_ARCH_KEYRING:-/usr/share/pacman/keyrings/archlinux.gpg}
gpg --no-options --batch --homedir "$scratch/keys" --dearmor \
    --output "$scratch/keys/archlinux.gpg" -- "$keyring"

python_package=python-3.14.8-1-x86_64.pkg.tar.zst
sqlite_package=sqlite-3.54.0-1-x86_64.pkg.tar.zst
for package in "$python_package" "$sqlite_package"; do
    for file in "$package" "$package.sig"; do
        if (( $# )); then
            cp -- "$1/$file" "$scratch/$file"
        else
            name=${package%%-*}
            curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
                --output "$scratch/$file" "https://archive.archlinux.org/packages/${name:0:1}/$name/$file"
        fi
    done
done

(
    cd -- "$scratch"
    sha256sum --check <<SUMS
5195a93a744ca27725e6f6c4128d460899a8c3d5b887baaed9e42d582130a4f0  $python_package
c5e40a46c5ddec7e44f8cad475e39344fedc7f01fc2b2bb87c0c7862f4b942f3  $sqlite_package
SUMS
) >&2
for package in "$python_package" "$sqlite_package"; do
    gpgv --homedir "$scratch/keys" --keyring "$scratch/keys/archlinux.gpg" \
        "$scratch/$package.sig" "$scratch/$package"
done

bsdtar -xf "$scratch/$python_package" -C "$stage" \
    usr/include/python3.14 usr/lib/python3.14 usr/lib/libpython3.14.so.1.0
bsdtar -xf "$scratch/$sqlite_package" -C "$stage" \
    usr/lib/libsqlite3.so.0 usr/lib/libsqlite3.so.3.54.0

# Use the package's CPython entry point and private libraries when an absolute
# venv interpreter path is executed by systemd or a multiprocessing worker.
# DT_RPATH also supplies libsqlite3 to the stdlib's dynamically loaded extension.
cc -x c - -x none -I "$stage/usr/include/python3.14" \
    "$stage/usr/lib/libpython3.14.so.1.0" '-Wl,--disable-new-dtags,-rpath,$ORIGIN/../lib' \
    -o "$stage/usr/bin/python3.14" <<'C'
#include <Python.h>

int main(int argc, char **argv) {
    return Py_BytesMain(argc, argv);
}
C
check_runtime "$stage"
mv -T --no-clobber -- "$stage" "$runtime"
check_runtime "$runtime"
printf '%s\n' "$runtime/usr/bin/python3.14"
