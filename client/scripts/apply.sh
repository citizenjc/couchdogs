#!/usr/bin/env bash
# Builds a Couchdogs client source tree: clone the upstream Moonlight release
# pinned in client/moonlight-<flavor>/UPSTREAM, check the commit, copy assets/
# over the tree (committed, so the patches may rename or delete those files),
# generate the modification notice from the pin, then git-am our patch series
# in name order. CI runs this before every build; a patch that stops applying
# fails the build, which is the signal to rebase the series on the new
# release.
#
#   apply.sh <qt|android> <dest-dir>
#
set -euo pipefail

usage() {
	echo "usage: apply.sh <qt|android> <dest-dir>" >&2
	exit 2
}

[ $# -eq 2 ] || usage
FLAVOR=$1
DEST=$2
case $FLAVOR in
qt | android) ;;
*) usage ;;
esac

# APPLY_ROOT is the client/ folder holding the pins, assets and patches.
# The test points it at a throwaway tree; CI uses the default.
APPLY_ROOT=${APPLY_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
DIR=$APPLY_ROOT/moonlight-$FLAVOR

die() {
	echo "apply.sh: $1" >&2
	exit 1
}

[ -f "$DIR/UPSTREAM" ] || die "no UPSTREAM pin at $DIR/UPSTREAM"

# The pin file is shell KEY=value lines (REPO=, TAG=, COMMIT=).
REPO=
TAG=
COMMIT=
# The path is pinned by us, so the file is safe to source; shellcheck cannot
# follow a dynamic path and UPSTREAM is not committed shell code to lint.
# shellcheck disable=SC1090,SC1091
. "$DIR/UPSTREAM"
[ -n "$REPO" ] && [ -n "$TAG" ] && [ -n "$COMMIT" ] ||
	die "UPSTREAM at $DIR/UPSTREAM must set REPO, TAG and COMMIT"

# The modification notice is generated from the pin rather than shipped as a
# committed asset: the upstream tag and commit it names must always be the
# ones actually applied, and a typed copy would go silently stale the day
# UPSTREAM moves. The Qt packaging copies it from the tree root; the Android
# build packs it as an APK asset.
write_notice() { # <output-file>
	cat >"$1" <<EOF
Couchdogs client
================

This program is a modified version of moonlight-$FLAVOR $TAG
($REPO), copyright the Moonlight Game Streaming Project and
contributors, released under the GNU General Public License
version 3 (see the LICENSE file shipped with this program).

It was modified by the Couchdogs project, November 2026: renamed
to Couchdogs, new icons, and Couchdogs servers listed first and
opened directly. The modifications are released under the same
licence, GPLv3.

Moonlight is a project of the Moonlight Game Streaming Project:
https://moonlight-stream.org

Corresponding source, as the GPLv3 requires:
  Couchdogs repository   https://github.com/citizenjc/couchdogs
  Our changes            client/moonlight-$FLAVOR/patches/ in that repository
  Upstream release       $REPO
                         tag $TAG, commit $COMMIT
  Rebuild with           bash client/scripts/apply.sh $FLAVOR <dir>
  This exact build       Couchdogs-client-source.tar.gz, attached to the
                         release that shipped this package
EOF
}

git clone --quiet --branch "$TAG" --recursive "$REPO" "$DEST" ||
	die "clone of $REPO at $TAG failed"

# The pin is the whole point: refuse anything but the recorded commit, so a
# moved or repointed tag can never build silently.
HEAD_COMMIT=$(git -C "$DEST" rev-parse HEAD)
[ "$HEAD_COMMIT" = "$COMMIT" ] ||
	die "$REPO tag $TAG is $HEAD_COMMIT, UPSTREAM pins $COMMIT"

# An empty assets/ folder (the scaffold's default) is no assets at all. The
# generated notice is written even when there are none, so the commit below
# always has something to keep.
if [ -d "$DIR/assets" ] && [ -n "$(ls -A "$DIR/assets")" ]; then
	cp -a "$DIR/assets/." "$DEST/"
fi

# The notice is written after the assets so a committed copy can never replace
# it: the pin's tag and commit must be the ones the package names.
write_notice "$DEST/NOTICE-Couchdogs.txt"
if [ "$FLAVOR" = android ]; then
	mkdir -p "$DEST/app/src/main/assets"
	write_notice "$DEST/app/src/main/assets/NOTICE-Couchdogs.txt"
fi

# The assets and the generated notice are committed before the series is
# applied: a patch may rename or delete a file an asset replaced, and git am
# refuses to do either to an uncommitted local change.
git -C "$DEST" add -A
git -C "$DEST" -c user.name=couchdogs -c user.email=couchdogs@invalid \
	commit -qm "Couchdogs assets"

for patch in "$DIR"/patches/*.patch; do
	[ -e "$patch" ] || continue
	name=$(basename "$patch")
	# git am needs an identity to record the committer; the author comes
	# from the patch itself.
	if ! git -C "$DEST" -c user.name=couchdogs \
		-c user.email=couchdogs@invalid am --3way "$patch"; then
		die "patch $name failed to apply (rebase the series on $TAG and regenerate it with git format-patch)"
	fi
done
