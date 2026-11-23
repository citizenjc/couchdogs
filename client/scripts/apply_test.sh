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
make_client_tree() { # <flavor>
	rm -rf "$CLIENT"
	mkdir -p "$CLIENT/moonlight-$1/patches" "$CLIENT/moonlight-$1/assets"
	printf 'REPO=file://%s\nTAG=v1\nCOMMIT=%s\n' "$UP" "$UP_COMMIT" \
		>"$CLIENT/moonlight-$1/UPSTREAM"
}

run_apply() { # <flavor> <dest>
	APPLY_ROOT=$CLIENT bash "$APPLY" "$1" "$2"
}

# 1. The good patch applies, and assets/ are copied over the tree.
make_client_tree qt
cp "$WORK/0001-good.patch" "$CLIENT/moonlight-qt/patches/"
echo extra >"$CLIENT/moonlight-qt/assets/extra.txt"
run_apply qt "$WORK/dest-good" || fail "good patch series should apply"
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
make_client_tree qt
cp "$WORK/0001-rename.patch" "$CLIENT/moonlight-qt/patches/"
echo asset >"$CLIENT/moonlight-qt/assets/file.txt"
run_apply qt "$WORK/dest-rename" || fail "renaming an asset file should apply"
[ ! -e "$WORK/dest-rename/file.txt" ] || fail "file.txt should be gone"
grep -q '^asset$' "$WORK/dest-rename/renamed.txt" ||
	fail "renamed.txt should carry the asset's content"

# 3. The bad patch fails the run and is named in the output.
make_client_tree qt
cp "$WORK/0001-good.patch" "$WORK/0002-bad.patch" \
	"$CLIENT/moonlight-qt/patches/"
if run_apply qt "$WORK/dest-bad" >"$WORK/bad.out" 2>&1; then
	fail "bad patch series should fail"
fi
grep -q '0002-bad.patch' "$WORK/bad.out" ||
	fail "failure output does not name 0002-bad.patch: $(cat "$WORK/bad.out")"

# 4. A wrong COMMIT pin is refused.
make_client_tree qt
printf 'REPO=file://%s\nTAG=v1\nCOMMIT=%s\n' "$UP" \
	"$(printf '0%.0s' $(seq 40))" >"$CLIENT/moonlight-qt/UPSTREAM"
if run_apply qt "$WORK/dest-wrong" >"$WORK/wrong.out" 2>&1; then
	fail "wrong COMMIT should fail"
fi

# 5. The modification notice is generated from the pin, so a moved UPSTREAM
# can never ship a stale tag or commit in the packages.
make_client_tree qt
cp "$WORK/0001-good.patch" "$CLIENT/moonlight-qt/patches/"
run_apply qt "$WORK/dest-notice" || fail "notice run should apply"
NOTICE=$WORK/dest-notice/NOTICE-Couchdogs.txt
grep -q 'modified version of moonlight-qt v1$' "$NOTICE" ||
	fail "notice does not name the pinned flavor and tag"
grep -q "commit $UP_COMMIT" "$NOTICE" ||
	fail "notice does not name the pinned commit"

# 6. The android flavor lands the notice where the build packs it as an APK
# asset, so a hand-built tree bundles it as CI's build does.
make_client_tree android
cp "$WORK/0001-good.patch" "$CLIENT/moonlight-android/patches/"
run_apply android "$WORK/dest-android" || fail "android run should apply"
grep -q "commit $UP_COMMIT" \
	"$WORK/dest-android/app/src/main/assets/NOTICE-Couchdogs.txt" ||
	fail "android notice asset does not name the pinned commit"

# 7. The generated notice is written after the assets, so a stale notice
# committed as an asset can never replace the one naming the actual pin.
make_client_tree qt
cp "$WORK/0001-good.patch" "$CLIENT/moonlight-qt/patches/"
echo stale >"$CLIENT/moonlight-qt/assets/NOTICE-Couchdogs.txt"
run_apply qt "$WORK/dest-notice-order" || fail "notice order run should apply"
grep -q "commit $UP_COMMIT" "$WORK/dest-notice-order/NOTICE-Couchdogs.txt" ||
	fail "an asset notice replaced the one generated from the pin"

echo "apply_test: all cases passed"
