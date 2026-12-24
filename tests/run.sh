#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
build="$(mktemp -d "${TMPDIR:-/tmp}/solo-pro-tests.XXXXXXXX")"
cleanup_test_build() {
    if [ -f "$build/test" ]; then unlink "$build/test"; fi
    rmdir "$build"
}
trap cleanup_test_build EXIT
trap 'exit 1' HUP INT TERM
cc -std=c11 -O2 -Wall -Wextra -Werror -pedantic -Isrc \
    src/protocol.c src/recovery.c tests/test.c -o "$build/test"
"$build/test"
