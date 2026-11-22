# M8b Couchdogs client Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A "Couchdogs" client app for Windows, macOS, Linux x86_64 and Android, built in this repo's CI as small patch series on pinned Moonlight releases, that opens straight into the Couchdogs home.

**Architecture:** `client/moonlight-qt/` and `client/moonlight-android/` each hold an `UPSTREAM` pin, `patches/NNNN-*.patch` (applied with `git am`), `assets/` and a README. `scripts/apply.sh` clones the pin and applies the series; `.github/workflows/client.yml` builds each platform with upstream's own build scripts and publishes on `client-v*` tags. The only new logic (when to auto-open) lives in one small pure file per platform with its own unit test. The M8 Python launcher is removed and the LAN page links the new release.

**Tech Stack:** C++/Qt 6 + QML (moonlight-qt), Java + Gradle + NDK (moonlight-android), JUnit 4, GitHub Actions, bash, Python (stack/web).

**Spec:** `docs/superpowers/specs/2026-11-22-m8b-couchdogs-client-design.md`, ADR 0040.

## Global Constraints

- Upstreams: moonlight-qt `https://github.com/moonlight-stream/moonlight-qt` (pin latest release tag, v6.2.0 or newer; head checked 2026-11-22 `2dc63d1`), moonlight-android `https://github.com/moonlight-stream/moonlight-android` (pin latest release tag, v12.2 or newer; head `b48494c`). Clones in `/home/paseo/.tmp/couchdogs/mlq/src` and `mla/src` for reading.
- GPLv3: every patch, asset folder and release says so and credits "the Moonlight Game Streaming Project".
- Name "Couchdogs" everywhere the user sees the app name. About: "Couchdogs client, based on Moonlight <version> by the Moonlight Game Streaming Project", links to both repos.
- Qt identity: organisation "Couchdogs", domain "couchdogs.org", application "Couchdogs" (replaces `main.cpp:435-437`), so settings and pairing identity live apart from stock Moonlight. Auto update check off.
- Android: `applicationId "org.couchdogs.client"`, nonRoot flavor only, label "Couchdogs". Never `com.limelight*`.
- Serverinfo marker: `<Couchdogs>N</Couchdogs>` (integer, `1` today). Absent or not an integer > 0 = not a Couchdogs server.
- The app to open is named exactly "Couchdogs".
- Pair dialog text: "Enter <PIN> on your Couchdogs home or its web page".
- Opening state text: "Opening Couchdogs on <name>", with Cancel (B, Esc, Back, click). Timeout 10 s, then host list.
- Setting: "Open Couchdogs on start", default on.
- Auto-open only on a cold start; never after a stream ends, never on Android activity recreation, never twice per process.
- Release assets: `Couchdogs-windows-x64.zip`, `Couchdogs-macos.dmg`, `Couchdogs-linux-x86_64.AppImage`, `Couchdogs-android.apk`. Tags `client-vX.Y.Z`; `workflow_dispatch` builds without uploading.
- Android signing: environment `client-signing` with secrets `ANDROID_KEYSTORE_B64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD` (owner creates them; never handled by the agent). Without them: debug-signed APK. Desktop unsigned.
- Workflow actions pinned by commit SHA (as `launcher.yml` does today); build jobs `permissions: contents: read`, only the release job gets `contents: write`.
- Env rename: `LAUNCHER_RELEASES_URL` becomes `CLIENT_RELEASES_URL`, default the repo's latest release.
- Repo rules: no host details (run the grep in `AGENTS.local.md` before every push), no em dashes in docs, bash `set -euo pipefail`, shellcheck-clean, docs in the same commit. Never stage the mode-only changes already in the working tree (see `git status` at start).

## Review Focus

1. **A remembered server that now fails at once** (paired cert revoked, "Couchdogs" app missing, stream start error): the app must land on the host list or app grid once, not retry. Pinned by `autoopen` tests `noSecondAttemptInProcess` (both platforms) and Task 3/6 Step "missing app".
2. **The remembered server answers but is no longer paired** (unpaired from the Couchdogs side): no auto-open, the host shows as unpaired and selecting it runs the Couchdogs pair text. Pinned by tests `unpairedDoesNotOpen`.
3. **Two Couchdogs servers on the LAN, or the remembered one changed address:** remembered by uuid only, so the right one opens; the other is just listed first. Pinned by tests `matchesByUuidNotAddress`.
4. **Upgrading over stock Moonlight / installing beside it:** no shared settings or app id. Pinned by Task 2 and Task 5 checks (`QSettings` path and `aapt dump badging` package name).
5. **A malformed or missing `<Couchdogs>` element** (stock Wolf, Sunshine, garbage text): treated as not Couchdogs, nothing crashes. Pinned by tests `parseMarker` cases `""`, `"abc"`, `"0"`, `"-1"`, `"1"`, `"2"`.

---

### Task 1: Scaffold `client/`, apply script, Linux CI job

**Files:**
- Create: `client/README.md`, `client/moonlight-qt/UPSTREAM`, `client/moonlight-qt/README.md`, `client/moonlight-qt/patches/.gitkeep`, `client/moonlight-android/UPSTREAM`, `client/moonlight-android/README.md`, `client/moonlight-android/patches/.gitkeep`, `client/scripts/apply.sh`, `client/scripts/apply_test.sh`
- Create: `.github/workflows/client.yml`

**Interfaces:**
- Produces: `client/scripts/apply.sh <qt|android> <dest-dir>`: reads `client/moonlight-<x>/UPSTREAM` (shell `KEY=value` lines `REPO=`, `TAG=`, `COMMIT=`), clones `REPO` at `TAG` with submodules into `dest-dir`, checks `HEAD == COMMIT` (fails otherwise), copies `client/moonlight-<x>/assets/` over the tree if present, then `git -c user.name=couchdogs -c user.email=couchdogs@invalid am --3way` every `patches/*.patch` in name order. Exit non-zero on any failure, naming the patch that failed.
- Produces: workflow `client.yml` with job ids `linux`, `windows`, `macos`, `android`, `release`; each build job uploads one artifact named exactly as its release asset.

- [ ] **Step 1:** Write `apply_test.sh`: makes a throwaway local git repo with one commit and a tag, a fake `UPSTREAM` pointing at it (file:// URL), one patch that applies and one that does not; asserts `apply.sh` succeeds with the good patch and exits non-zero naming `0002-*.patch` with the bad one, and fails on a wrong `COMMIT`. Uses `APPLY_ROOT` env to point `apply.sh` at a temp client dir.
- [ ] **Step 2:** Run `bash client/scripts/apply_test.sh`; expected FAIL (no apply.sh).
- [ ] **Step 3:** Write `apply.sh` per the interface (`APPLY_ROOT` defaults to the repo's `client/`). Pin both `UPSTREAM` files to the latest release tags and their commits (`git ls-remote --tags`).
- [ ] **Step 4:** Run `bash client/scripts/apply_test.sh` (PASS) and `shellcheck client/scripts/*.sh` (clean).
- [ ] **Step 5:** `client.yml`: triggers `push: tags: ['client-v*']` and `workflow_dispatch`. Job `linux` copies upstream `build-appimage.yml` steps (ubuntu-22.04, their dependency install, `scripts/build-appimage.sh`) after `apply.sh qt src`, renames the output to `Couchdogs-linux-x86_64.AppImage`. Jobs `windows`, `macos`, `android` exist as stubs that echo "added in task N" so the file is complete; `release` needs all four, runs only on tags, creates the release with body naming both upstream tags and linking `client/`.
- [ ] **Step 6:** READMEs: what the folder is, GPLv3, credit, "follow a release: bump UPSTREAM, run apply.sh, fix conflicts, regenerate patches with `git format-patch`".
- [ ] **Step 7:** Commit on main (dispatch needs the workflow on the default branch), push after the grep, run `gh workflow run client.yml --ref main`; expected: `linux` green with an AppImage artifact (stock Moonlight under our name at this point).

### Task 2: Qt identity patch

**Files:**
- Create: `client/moonlight-qt/patches/0001-Couchdogs-identity.patch`, `client/moonlight-qt/assets/` (icons rendered from `brand/` at the sizes upstream ships: `app/moonlight.ico`, `app/moonlight.icns`, `app/res/moonlight.svg`, the AppImage/desktop icon PNGs)

**Interfaces:**
- Produces: organisation/app names per Global Constraints; window title and `.desktop`/Info.plist/AppImage name "Couchdogs"; About text per Global Constraints plus the client version (`COUCHDOGS_CLIENT_VERSION` define, from the `client-v*` tag in CI, "dev" otherwise); AutoUpdateChecker returns no update (keep the QML type registered, make `start()` a no-op) so QML stays unchanged.

- [ ] **Step 1:** Work in a scratch checkout from `apply.sh qt`. Change `main.cpp:435-437`, the window title, desktop entry, Info.plist name, About dialog, AutoUpdateChecker. Keep the executable/binary names upstream uses unless a build script needs otherwise; only user-visible names change.
- [ ] **Step 2:** Build locally on Linux if the container allows (qmake + Qt 6 dev packages), else rely on CI. Check: `strings` on the binary shows "Couchdogs" org; running it with `QT_QPA_PLATFORM=offscreen` creates `~/.config/Couchdogs/` not `~/.config/Moonlight Game Streaming Project/`.
- [ ] **Step 3:** `git format-patch -1` into `patches/`, run `apply.sh qt` fresh (applies cleanly).
- [ ] **Step 4:** Commit, push, dispatch; `linux` green, AppImage named and iconed Couchdogs.

### Task 3: Qt Couchdogs behaviour patch

**Files:**
- Create: `client/moonlight-qt/patches/0002-Couchdogs-servers.patch` touching `app/backend/nvcomputer.{h,cpp}` (marker), the host list model/QML (sort + mark), `app/gui/PcView.qml:303` (pair text), `app/settings/streamingpreferences.{h,cpp}` + `SettingsView.qml` (setting + remembered uuid), `app/main.cpp:1000-1049` (start), new `app/couchdogs/autoopen.h`, new QML "Opening Couchdogs" state.
- Create: `client/moonlight-qt/tests/autoopen_test.cpp`, `client/moonlight-qt/tests/run.sh`

**Interfaces:**
- Produces in `app/couchdogs/autoopen.h` (header-only, no Qt includes so the test builds with plain g++):
  - `int parseCouchdogsMarker(const std::string& text)` returns the version or 0.
  - `struct HostView { std::string uuid; bool online; bool paired; int couchdogs; };`
  - `enum class AutoOpen { Wait, Open, GiveUp, Off };`
  - `AutoOpen decideAutoOpen(bool enabled, bool coldStart, bool alreadyTried, const std::string& rememberedUuid, const std::vector<HostView>& hosts, int msSinceStart)`: Off if not enabled, not cold start, already tried or no remembered uuid; Open if the host with that uuid is online, paired and couchdogs > 0; GiveUp if that host is online but unpaired or not Couchdogs, or `msSinceStart >= 10000`; else Wait.
- `NvComputer` gains `int couchdogs` (from serverinfo, persisted like other fields). `StreamingPreferences` gains `bool openCouchdogsOnStart` (default true) and `QString lastCouchdogsUuid`.

- [ ] **Step 1:** Write `autoopen_test.cpp` (plain asserts, no framework) with: `parseMarker` cases `""`→0, `"abc"`→0, `"0"`→0, `"-1"`→0, `"1"`→1, `"2"`→2; `opensRememberedPairedOnline`; `waitsWhileOffline` (5000 ms → Wait); `givesUpAfter10s` (10000 → GiveUp); `unpairedDoesNotOpen` (→GiveUp); `matchesByUuidNotAddress` (two Couchdogs hosts, opens only the remembered uuid); `offWhenDisabled`; `offWhenNotColdStart`; `noSecondAttemptInProcess` (alreadyTried → Off); `offWithoutRememberedUuid`. `run.sh` compiles with `g++ -std=c++17 -I<src>/app` against a given source tree and runs it.
- [ ] **Step 2:** Run `client/moonlight-qt/tests/run.sh <scratch-tree>` before the header exists; expected FAIL (compile error).
- [ ] **Step 3:** Implement `autoopen.h`, then wire it: parse `<Couchdogs>` in `nvcomputer.cpp:135-158`; sort Couchdogs hosts first and show the mark in the host grid; replace the pair text with the Global Constraints copy for Couchdogs hosts (stock text for others); on pair success for a Couchdogs host, start its "Couchdogs" app; save `lastCouchdogsUuid` whenever a stream to a Couchdogs host starts; on the GUI cold start (not CLI modes) run `decideAutoOpen` on each computer-manager update until it returns non-Wait, show the "Opening Couchdogs on <name>" state with Cancel, and Open reuses the same path as the CLI `stream <host> <app>` launcher. GiveUp, Cancel, stream end all land on Moonlight's normal views. Missing "Couchdogs" app on the host: show Moonlight's normal app grid, no retry. Add the setting row.
- [ ] **Step 4:** `run.sh` PASS; add the test run to the `linux` job (after apply, before build).
- [ ] **Step 5:** `format-patch`, fresh `apply.sh qt`, commit, push, dispatch; `linux` green.

### Task 4: Qt Windows and macOS jobs

**Files:**
- Modify: `.github/workflows/client.yml` (jobs `windows`, `macos`)

- [ ] **Step 1:** Copy upstream `build-win-mac.yml` steps (their deps setup, aqtinstall pin, `scripts\build-arch.bat Release x64` + `generate-bundle.bat Release` on `windows-latest`, `scripts/generate-dmg.sh Release` on `macos-latest`), after `apply.sh qt` and the autoopen test. Windows output zipped as `Couchdogs-windows-x64.zip` (portable folder; no MSI), macOS dmg renamed `Couchdogs-macos.dmg`.
- [ ] **Step 2:** Dispatch; all three desktop jobs green; download artifacts and check names and that the dmg's app is "Couchdogs.app" or carries the Couchdogs name/icon.
- [ ] **Step 3:** Commit, push.

### Task 5: Android identity patch

**Files:**
- Create: `client/moonlight-android/patches/0001-Couchdogs-identity.patch` (`app/build.gradle`, strings, About), `client/moonlight-android/assets/` (launcher icons all densities, adaptive icon, TV banner `banner.png` replacement, from `brand/`)

**Interfaces:**
- Produces: nonRoot `applicationId "org.couchdogs.client"`, release `applicationIdSuffix` removed and label "Couchdogs"; root flavor builds disabled (variantFilter); `versionName` = `client-v` version without `v`, `versionCode` from the CI run (`CLIENT_VERSION_CODE` env, default upstream's); signing config reads `ANDROID_KEYSTORE_*` env and falls back to the debug key when unset.

- [ ] **Step 1:** Edit a scratch tree from `apply.sh android`; build `./gradlew assembleNonRootRelease` (CI or local if the SDK is available).
- [ ] **Step 2:** Check `aapt dump badging` on the APK: `package: name='org.couchdogs.client'`, `application-label:'Couchdogs'`, leanback launcher present.
- [ ] **Step 3:** `format-patch`, fresh apply, commit.

### Task 6: Android Couchdogs behaviour patch

**Files:**
- Create: `client/moonlight-android/patches/0002-Couchdogs-servers.patch` touching `NvHTTP.java` (~387, marker), `ComputerDetails.java` (field), `PcView.java` (sort, pair text at `doPair` 395, open after pair, auto-open + opening state), `strings.xml:41` (`pair_pairing_msg`), preferences XML + `PreferenceConfiguration` (setting + remembered uuid), new `app/src/main/java/com/limelight/couchdogs/AutoOpen.java`, new `app/src/test/java/com/limelight/couchdogs/AutoOpenTest.java`, `app/build.gradle` (`testImplementation 'junit:junit:4.13.2'`).

**Interfaces:**
- Produces `AutoOpen` mirroring Task 3: `static int parseMarker(String)`, `static final class Host { String uuid; boolean online; boolean paired; int couchdogs; }`, `enum Decision { WAIT, OPEN, GIVE_UP, OFF }`, `static Decision decide(boolean enabled, boolean coldStart, boolean alreadyTried, String rememberedUuid, List<Host> hosts, long msSinceStart)`, same rules and 10000 ms.
- Cold start = `onCreate` with `savedInstanceState == null` and a launcher intent; "already tried" is a static field on `AutoOpen` (once per process).
- Open = the same path `ShortcutTrampoline` / `ServerHelper.doStart` uses for an app named "Couchdogs".

- [ ] **Step 1:** Write `AutoOpenTest` with the same ten cases as Task 3 Step 1.
- [ ] **Step 2:** `./gradlew testNonRootDebugUnitTest` FAIL (class missing).
- [ ] **Step 3:** Implement `AutoOpen` and wire it as in Task 3 Step 3 (Android views: a small overlay or dialog "Opening Couchdogs on <name>" with a Cancel button; Back cancels). Missing app: app grid, no retry.
- [ ] **Step 4:** Tests PASS; `format-patch`, fresh apply, commit.

### Task 7: Android CI job and release

**Files:**
- Modify: `.github/workflows/client.yml` (job `android`, `release`)

- [ ] **Step 1:** Job `android` on ubuntu-latest: JDK 17, Android SDK/NDK at upstream's versions (from its `build.gradle`/CI), `apply.sh android src`, `./gradlew testNonRootDebugUnitTest assembleNonRootRelease` with `CLIENT_VERSION_CODE=${{ github.run_number }} + upstream versionCode`. On tags the job uses `environment: client-signing` and decodes `ANDROID_KEYSTORE_B64` to a temp file; on dispatch no environment, debug-signed. Output renamed `Couchdogs-android.apk`.
- [ ] **Step 2:** `release` job: downloads the four artifacts, `gh release create "$GITHUB_REF_NAME"` with the four files and the body (upstream tags, link to `client/`, GPLv3, first-open warning for unsigned desktop builds).
- [ ] **Step 3:** Dispatch; all four build jobs green, `release` skipped. Commit, push.

### Task 8: LAN page, env rename, launcher removal, docs

**Files:**
- Modify: `stack/web/web.py:85-99,337-341,448`, `stack/web/static/index.html:76-83`, `stack/compose.yml:268-271`, `stack/.env.example:122-124`, `stack/tests/test_web.py:523-551`, `stack/tests/test_compose.py:40`
- Delete: `client/launcher/`, `.github/workflows/launcher.yml`
- Modify: `README.md` (credits for moonlight-qt and moonlight-android, getting the app), `docs/architecture.md`, `docs/roadmap.md` (M8b), `docs/upstream.md` (both forks: nothing to offer upstream yet is fine), `local/tv-checks.md` (the owner checks from the spec's "Checks that need the owner")

**Interfaces:**
- `web.py`: `DEFAULT_CLIENT_URL` (repo's `releases/latest`), `client_url(env)` reading `CLIENT_RELEASES_URL`; placeholder renamed accordingly.

- [ ] **Step 1:** Update tests first: `test_web.py` expects `CLIENT_RELEASES_URL`, the page lists Windows, macOS, Linux and Android downloads and no "Create shortcut" tip; `test_compose.py:40` expects `CLIENT_RELEASES_URL` on `web`.
- [ ] **Step 2:** `uv run --with pytest pytest stack/tests/test_web.py stack/tests/test_compose.py -q`; expected FAIL.
- [ ] **Step 3:** Implement the rename and page copy; remove the launcher folder and workflow.
- [ ] **Step 4:** Full `uv run --with pytest pytest stack/tests -q` PASS; `grep -rn LAUNCHER_ stack docs README.md` returns only history in ADRs.
- [ ] **Step 5:** Docs as listed; host-detail grep clean; commit, push.

### Done when

- `client.yml` dispatch on main is green for linux, windows, macos, android with both unit tests run.
- The host rollout of `web` (runner image) is a separate step with the owner's go, like every rollout.
- The owner creates `client-signing`, then a `client-v0.1.0` tag publishes the four assets.
