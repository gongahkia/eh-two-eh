#!/bin/sh
set -eu

if [ "$(uname -sm)" != 'Darwin arm64' ]; then
    printf '%s\n' 'The APFS pilot needs an Apple Silicon Mac.' >&2
    exit 1
fi

python=$1
scratch=$(mktemp -d "${TMPDIR:-/tmp}/yc-apfs.XXXXXX")
scratch=$(cd "$scratch" && pwd -P)
volume=$scratch/volume
image=$scratch/pilot.sparseimage
mounted=no
cleanup() {
    if [ "$mounted" = yes ]; then
        hdiutil detach "$volume" || return
    fi
    if [ -d "$volume" ]; then
        rmdir "$volume" || return
    fi
    rm -f -- "$image"
    rmdir "$scratch"
}
trap cleanup EXIT
mkdir "$volume"
hdiutil create -size 256m -type SPARSE -fs 'Case-sensitive APFS' -volname YeokchamPilot \
    -uid "$(id -u)" -gid "$(id -g)" "$image"
hdiutil attach -owners on -nobrowse -mountpoint "$volume" "$image"
mounted=yes

YEOKCHAM_APFS_VOLUME="$volume" "$python" -m pytest -q -p no:cacheprovider \
    --basetemp="$volume/fixtures" python/tests/test_apfs_cli.py
