#!/usr/bin/env bash
# Builds and runs the Couchdogs auto-open unit test against a
# moonlight-qt source tree (one that apply.sh produced, or any
# checkout containing app/couchdogs/autoopen.h). The test is built
# with a plain C++ compiler and no Qt: the decision logic under test
# is Qt-free by design, so this runs wherever the series applies.
#
#   run.sh <moonlight-qt-src-tree>
#
set -euo pipefail

usage() {
	echo "usage: run.sh <moonlight-qt-src-tree>" >&2
	exit 2
}

[ $# -eq 1 ] || usage
SRC=$1

die() {
	echo "autoopen_test: $1" >&2
	exit 1
}

# A tree that applied the patch series has the header; a bare upstream
# tree does not, which is the expected failure before the patch exists.
[ -f "$SRC/app/backend/nvcomputer.h" ] ||
	die "$SRC does not look like a moonlight-qt source tree"

SCRIPT_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
[ -f "$SCRIPT_DIR/autoopen_test.cpp" ] ||
	die "autoopen_test.cpp not found next to run.sh"

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

g++ -std=c++17 -Wall -Wextra -o "$WORK/autoopen_test" \
	-I"$SRC/app" \
	"$SCRIPT_DIR/autoopen_test.cpp"

"$WORK/autoopen_test"
