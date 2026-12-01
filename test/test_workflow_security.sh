#!/bin/sh

set -eu

repository_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)

fail() {
  printf '%s\n' "workflow-security-test: $*" >&2
  exit 1
}

assert_pin() {
  workflow=$1
  action=$2
  revision=$3
  tag=$4
  line=$(grep -F "uses: $action@$revision" "$repository_root/$workflow" || true)
  [ -n "$line" ] || fail "$workflow does not pin $action to $revision"
  case "$line" in
    *"# $tag") ;;
    *) fail "$workflow does not record $action release tag $tag" ;;
  esac
}

find "$repository_root/.github/workflows" -type f -name '*.yml' -print |
  while IFS= read -r workflow; do
    sed -n 's/^[[:space:]]*[-]*[[:space:]]*uses:[[:space:]]*\([^[:space:]#]*\).*/\1/p' \
      "$workflow" |
      while IFS= read -r reference; do
        revision=${reference##*@}
        case "$revision" in
          '' | *[!0123456789abcdef]*)
            fail "mutable or malformed action reference $reference"
            ;;
        esac
        [ "${#revision}" -eq 40 ] \
          || fail "action reference is not a full commit SHA: $reference"
      done
  done

assert_pin .github/workflows/ci.yml actions/checkout \
  d23441a48e516b6c34aea4fa41551a30e30af803 v6.1.0
assert_pin .github/workflows/ci.yml actions/setup-python \
  e797f83bcb11b83ae66e0230d6156d7c80228e7c v6.0.0

printf '%s\n' 'workflow security test passed'
