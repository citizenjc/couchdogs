#!/usr/bin/env bash
# Tests for apply.sh. Builds a throwaway "upstream" repo with a tag, a fake
# client/ tree pointing at it via APPLY_ROOT, and patches that do and do not
# apply, then asserts apply.sh's behaviour end to end. Run it with:
#
#   bash client/scripts/apply_test.sh
#
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
APPLY=$SCRIPT_DIR/apply.sh

fail() {
	echo "apply_test: $1" >&2
	exit 1
}

command -v git >/dev/null 2>&1 || fail "git is required"

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# The fake upstream: one commit, tagged, so REPO/TAG/COMMIT all resolve.
UP=$WORK/upstream
git init -q "$UP"
echo hello >"$UP/file.txt"
git -C "$UP" add file.txt
git -C "$UP" -c user.name=fixture -c user.email=fixture@invalid \
	commit -qm "first"
UP_COMMIT=$(git -C "$UP" rev-parse HEAD)
git -C "$UP" tag v1

# A good patch, made the way real ones are: a commit on top of the tag,
# exported with git format-patch.
git clone -q "file://$UP" "$WORK/patchsrc"
echo world >>"$WORK/patchsrc/file.txt"
git -C "$WORK/patchsrc" -c user.name=fixture -c user.email=fixture@invalid \
	commit -qam "good change"
git -C "$WORK/patchsrc" format-patch -1 --stdout >"$WORK/0001-good.patch"

# A bad patch: context that never existed, so git am --3way cannot apply it.
cat >"$WORK/0002-bad.patch" <<'EOF'
From: Fixture <fixture@invalid>
Subject: [PATCH] bad change

---
 file.txt | 2 +-
 1 file changed, 1 insertion(+), 1 deletion(-)

diff --git a/file.txt b/file.txt
--- a/file.txt
+++ b/file.txt
@@ -1 +1 @@
-goodbye
+farewell
EOF

# The fake client/ tree that apply.sh reads instead of the real one.
CLIENT=$WORK/client
make_client_tree() {
	rm -rf "$CLIENT"
	mkdir -p "$CLIENT/moonlight-qt/patches" "$CLIENT/moonlight-qt/assets"
	printf 'REPO=file://%s\nTAG=v1\nCOMMIT=%s\n' "$UP" "$UP_COMMIT" \
		>"$CLIENT/moonlight-qt/UPSTREAM"
}

run_apply() { # <dest>
	APPLY_ROOT=$CLIENT bash "$APPLY" qt "$1"
}

# 1. The good patch applies, and assets/ are copied over the tree.
make_client_tree
cp "$WORK/0001-good.patch" "$CLIENT/moonlight-qt/patches/"
echo extra >"$CLIENT/moonlight-qt/assets/extra.txt"
run_apply "$WORK/dest-good" || fail "good patch series should apply"
grep -q '^world$' "$WORK/dest-good/file.txt" ||
	fail "good patch did not change file.txt"
[ -f "$WORK/dest-good/extra.txt" ] || fail "assets/ were not copied"

# 2. A patch may rename a file an asset replaced: the assets are committed
# before the series is applied, so the rename carries the asset's content.
git clone -q "file://$UP" "$WORK/renamesrc"
git -C "$WORK/renamesrc" mv file.txt renamed.txt
git -C "$WORK/renamesrc" -c user.name=fixture -c user.email=fixture@invalid \
	commit -qm "rename the file"
git -C "$WORK/renamesrc" format-patch -1 --stdout >"$WORK/0001-rename.patch"
make_client_tree
cp "$WORK/0001-rename.patch" "$CLIENT/moonlight-qt/patches/"
echo asset >"$CLIENT/moonlight-qt/assets/file.txt"
run_apply "$WORK/dest-rename" || fail "renaming an asset file should apply"
[ ! -e "$WORK/dest-rename/file.txt" ] || fail "file.txt should be gone"
grep -q '^asset$' "$WORK/dest-rename/renamed.txt" ||
	fail "renamed.txt should carry the asset's content"

# 3. The bad patch fails the run and is named in the output.
make_client_tree
cp "$WORK/0001-good.patch" "$WORK/0002-bad.patch" \
	"$CLIENT/moonlight-qt/patches/"
if run_apply "$WORK/dest-bad" >"$WORK/bad.out" 2>&1; then
	fail "bad patch series should fail"
fi
grep -q '0002-bad.patch' "$WORK/bad.out" ||
	fail "failure output does not name 0002-bad.patch: $(cat "$WORK/bad.out")"

# 4. A wrong COMMIT pin is refused.
make_client_tree
printf 'REPO=file://%s\nTAG=v1\nCOMMIT=%s\n' "$UP" \
	"$(printf '0%.0s' $(seq 40))" >"$CLIENT/moonlight-qt/UPSTREAM"
if run_apply "$WORK/dest-wrong" >"$WORK/wrong.out" 2>&1; then
	fail "wrong COMMIT should fail"
fi

echo "apply_test: all cases passed"
