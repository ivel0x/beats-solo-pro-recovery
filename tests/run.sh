#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
build="$(mktemp -d "${TMPDIR:-/tmp}/solo-pro-tests.XXXXXXXX")"
cleanup_test_build() {
    if [ -f "$build/test" ]; then unlink "$build/test"; fi
    if [ -f "$build/history" ]; then unlink "$build/history"; fi
    rmdir "$build"
}
trap cleanup_test_build EXIT
trap 'exit 1' HUP INT TERM
cc -std=c11 -O2 -Wall -Wextra -Werror -pedantic -Isrc \
    src/protocol.c src/recovery.c tests/test.c -o "$build/test"
"$build/test"
if [ "$(uname -s)" = Darwin ]; then
    cc -std=gnu11 -fobjc-arc -Wall -Wextra -Werror -Isrc src/history.m tests/test_history.m \
        -framework Foundation -o "$build/history"
    "$build/history" "$build"
fi
