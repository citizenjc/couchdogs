# M8: Moonlight "Open on start" Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A patched moonlight-qt 6.2.0 that opens one chosen host by itself at start (straight into its Couchdogs home), built in CI for Windows, macOS and Linux and linked from the LAN page.

**Architecture:** The repo keeps a patch series against a pinned upstream tag in `client/moonlight-qt/`, never a copy of Moonlight's source. `apply.sh` checks out the tag and applies the patches; a GitHub workflow runs the same steps as upstream's own build workflows after that and publishes a release. The patch is generic (any Sunshine, Wolf or Couchdogs host) and changes nothing for a user who never turns the switch on.

**Tech Stack:** moonlight-qt 6.2.0 (Qt 6, QML, C++), git patches, GitHub Actions, our LAN page (`stack/web`, Python + plain JS).

**Spec:** `docs/superpowers/specs/2026-11-21-m8-moonlight-open-on-start-design.md`, ADR 0039 (approved by the owner 2026-11-21). The server's mDNS announce is already done (`961456a`) and out of this plan.

## Global Constraints

- Upstream pin: moonlight-qt tag `v6.2.0`, commit `de2467e433821664cdd2224aad8c89a625be1ad9`, with submodules.
- Version string: upstream `app/version.txt` plus `-couchdogs1` (bump the suffix per patch release).
- Licence: the builds are GPL-3.0; each release links the pinned tag and the patch files; README credits Moonlight.
- The word "Couchdogs" must not appear in the patch. Anything Couchdogs-shaped is detected generically (a host with exactly one app).
- A user who never turns "Open on start" on sees no change, except the one-time question in Task 3 (only for a host with exactly one app).
- No host details, no em dashes in docs (AGENTS.md). Builds are unsigned; the README says how to get past the first-open warning.
- Stored in Moonlight's own `QSettings`: key `openonstart/uuid` (host uuid, empty = off) and `openonstart/asked` (bool). One key means at most one host by construction (my call; the spec said "stored with the host", one global key is the same behaviour with no per-host cleanup).
- Wait for the host at start: 10 s (my call). Skip: B on the pad or Esc during the wait (my call; replaces "hold at start", which QML cannot read reliably before the window has focus).

## Review Focus

1. The chosen host is deleted, or its uuid no longer matches any host: start must show the normal host list with no error and clear the key. Test in Task 1 (`deleteHost` clears it) and Task 2 (unknown uuid = no auto-open).
2. The host is online but not paired (pairing was removed on the server): no auto-open, no pairing dialog popping up by itself; the normal list with the "not found" line replaced by "<name> needs pairing". Task 2.
3. The stream ends or fails to start after an auto-open: the user lands on the host list, never in a loop that starts the stream again. Task 2 (AppView pops itself once after an auto-opened direct launch).
4. Command-line runs (`moonlight stream <host> <app>`, `moonlight pair`, `moonlight list`) never auto-open: PcView is not loaded there, but the check must not live in `main.cpp`. Task 2 manual check list.
5. The host comes online after the 10 s wait: no late auto-open (the user may already be elsewhere). Task 2.

---

## File Structure

```
client/moonlight-qt/
  PIN                         upstream tag + commit, one per line
  apply.sh                    checkout of the pin into a given folder + git apply of patches/*.patch
  patches/0001-open-on-start-setting.patch     storage + model (Task 1)
  patches/0002-open-on-start-at-launch.patch   PcView/AppView start-up path + menu (Task 2)
  patches/0003-open-on-start-question.patch    one-time question for single-app hosts (Task 3)
  README.md                   what the patch does, how to build locally, how to rebase on a new tag
.github/workflows/client.yml  CI build + release (Task 4)
stack/web/static/index.html, web.js, web.css, stack/web/web.py   "Get the app" (Task 5)
README.md, docs/architecture.md, docs/roadmap.md, docs/decisions/0039-moonlight-open-on-start.md   docs (Task 6)
```

Patches are made with `git format-patch` from a work checkout (`/home/paseo/.tmp/m8src/moonlight-qt`, already cloned at the pin) so each patch rebases on its own. A build check: Moonlight has no unit tests for views, so each patch task's test is (a) `apply.sh` applies the series cleanly on a fresh checkout and (b) the app compiles. The Paseo container has no compiler: compile in a throwaway container on this machine if Docker is reachable, else the CI run in Task 4 is the compile check and Tasks 1 to 3 are reviewed as diffs, said plainly in the report.

---

### Task 1: Pin, apply script, and the stored setting

**Files:**
- Create: `client/moonlight-qt/PIN`, `client/moonlight-qt/apply.sh`, `client/moonlight-qt/patches/0001-open-on-start-setting.patch`, `client/moonlight-qt/README.md` (stub: pin and how to apply; Task 6 completes it)
- Patch touches: `app/backend/computermanager.{h,cpp}`, `app/gui/computermodel.{h,cpp}`, `app/version.txt`

**Interfaces:**
- Produces (C++, exposed to QML):
  - `ComputerManager::openOnStartUuid() -> QString` (Q_INVOKABLE), `ComputerManager::setOpenOnStartUuid(QString uuid)` (Q_INVOKABLE; empty clears), both on `QSettings` key `openonstart/uuid`.
  - `ComputerManager::deleteHost` clears the key when it deletes that host.
  - `ComputerModel` role `OpenOnStartRole` named `"openOnStart"` (bool: this row's uuid equals the stored one).
  - `ComputerModel::setOpenOnStart(int computerIndex, bool on)` (Q_INVOKABLE): on stores this host's uuid (replacing any other), off clears; emits `dataChanged` for every row. When turning on and the host's app list has exactly one non-hidden app, sets that app's `directLaunch = true` through the same path `AppModel::setAppDirectLaunch` uses (`NvComputer` app list + `ComputerManager::clientSideAttributeUpdated`).
  - `ComputerModel::openOnStartIndex() -> int` (Q_INVOKABLE; -1 when unset or no host has that uuid).
- `apply.sh <dir>`: `set -euo pipefail`; clones `https://github.com/moonlight-stream/moonlight-qt.git` at the tag in `PIN` into `<dir>` with `--recurse-submodules --depth 1` (skips the clone when `<dir>` already is that commit), checks `git rev-parse HEAD` equals the pinned commit (fails otherwise), then `git apply --index` each `patches/*.patch` in order. shellcheck-clean.

- [ ] **Step 1:** In the work checkout, make a branch `open-on-start` at the pin. Write the C++ above. `app/version.txt`: append `-couchdogs1`.
- [ ] **Step 2:** Compile check (see File Structure). Expected: builds with no new warnings.
- [ ] **Step 3:** `git format-patch -1 -o client/moonlight-qt/patches/` (rename to `0001-open-on-start-setting.patch`). Write `PIN`, `apply.sh`, README stub.
- [ ] **Step 4:** Run `client/moonlight-qt/apply.sh /home/paseo/.tmp/m8apply` on an empty folder. Expected: exit 0, `git -C /home/paseo/.tmp/m8apply status --short` shows only the patched files. Run `shellcheck client/moonlight-qt/apply.sh`: clean.
- [ ] **Step 5:** Commit: `client: pin moonlight-qt 6.2.0, store an Open on start host (M8)`.

### Task 2: Open the host at start, menu switch, return to the list

**Files:**
- Create: `client/moonlight-qt/patches/0002-open-on-start-at-launch.patch`
- Patch touches: `app/gui/PcView.qml`, `app/gui/AppView.qml`

**Interfaces:**
- Consumes: Task 1's `openOnStart` role, `setOpenOnStart`, `openOnStartIndex`, `openOnStartUuid`.
- Produces: AppView property `bool popAfterStream` (default false).

Behaviour (spec "Client" points 1 to 4):
- Host context menu: a checkable `NavigableMenuItem` "Open on start", `checked: model.openOnStart`, `onTriggered: computerModel.setOpenOnStart(index, !model.openOnStart)`, placed after "View All Apps", always visible.
- PcView, first `StackView.onActivated` only (a `property bool startChecked` guard): if `openOnStartIndex() >= 0`, show a line in the empty-area Row style, "Opening %1... Press B or Esc to stay here", and start a 10 s `Timer`. On each `computerModel` `dataChanged`/`rowsInserted` while waiting: if that row is online, paired and serverSupported, stop the timer and push AppView exactly like `onClicked` does, with `popAfterStream: true`. Online but not paired: stop waiting, line "%1 needs pairing". Timer ends: line "%1 was not found" (stays until the user moves). Esc/B (`Keys.onEscapePressed`, which SDL pad navigation sends for B) during the wait: stop, hide the line.
- AppView: when `popAfterStream` and the direct launch has started (`showGames` was set by the existing direct-launch branch), the next `StackView.onActivated` calls `stackView.pop()` so the user lands on the host list. Without a direct-launch app, AppView stays as the grid (normal behaviour).

- [ ] **Step 1:** Write the QML on top of Task 1's branch.
- [ ] **Step 2:** Compile check. Expected: builds; `qmllint` (if present in the build image) reports no new errors on the two files.
- [ ] **Step 3:** Manual check on a Linux desktop build when one exists (else listed for the owner in `local/tv-checks.md` by the orchestrator): switch on, restart, lands in the stream; quit the stream, lands on the host list; restart with the host off, "not found" line after 10 s and no late open when it comes up; Esc during the wait; delete the host, restart, plain list; `moonlight list` and `moonlight stream` behave as stock.
- [ ] **Step 4:** `git format-patch` into `patches/0002-open-on-start-at-launch.patch`; `apply.sh` on a fresh folder applies 0001 and 0002. Commit: `client: open the chosen host at start and return to the list after (M8)`.

### Task 3: One-time question for a single-app host

**Files:**
- Create: `client/moonlight-qt/patches/0003-open-on-start-question.patch`
- Patch touches: `app/gui/AppView.qml`, `app/backend/computermanager.{h,cpp}` (or `computermodel`)

**Interfaces:**
- Consumes: Task 1's `openOnStartUuid`, `setOpenOnStart`.
- Produces: `ComputerManager::openOnStartAsked() -> bool`, `setOpenOnStartAsked(bool)` on `QSettings` key `openonstart/asked`.

Behaviour: when an AppView's app list first holds exactly one app, `openOnStartUuid()` is empty and `openOnStartAsked()` is false, open a `NavigableMessageDialog` "Open %1 every time Moonlight starts?" with Yes/No. Either answer sets `asked`. Yes calls `setOpenOnStart` for this host (which also turns Direct Launch on for that one app, Task 1). Not shown in "View All Apps" (`showHiddenGames`) or while a direct launch is starting.

- [ ] **Step 1:** Write it; compile check.
- [ ] **Step 2:** Manual check (or listed for the owner): a fresh Moonlight config, pair a single-app host, open it: the question shows once; No, reopen: no question; Sunshine with several apps: never asked.
- [ ] **Step 3:** Patch file, `apply.sh` applies 0001 to 0003. Commit: `client: ask once to open a single-app host on start (M8)`.

### Task 4: CI build and release

**Files:**
- Create: `.github/workflows/client.yml`

**Interfaces:**
- Consumes: `client/moonlight-qt/apply.sh <dir>`.
- Produces: on a tag `client-v*`, a GitHub release with the Windows installer and portable zip, the macOS dmg, the Linux x86_64 AppImage, and a body linking the pinned upstream tag and `client/moonlight-qt/patches/`. `workflow_dispatch` builds and uploads artifacts only.

Jobs mirror upstream's `.github/workflows/build-appimage.yml` and `build-win-mac.yml` at the pin step for step (same runner images, Qt versions, `setup-deps`, build scripts, artifact names), with the upstream checkout replaced by: checkout of this repo, then `bash client/moonlight-qt/apply.sh moonlight-qt` and `working-directory: moonlight-qt` for the rest. Drop upstream's signing steps and the Steam Link job. Actions pinned by commit hash like `images.yml`. `permissions: contents: read`, the release job alone gets `contents: write`.

- [ ] **Step 1:** Write the workflow; `actionlint` if available (`uv run --no-project --with actionlint-py actionlint .github/workflows/client.yml`). Expected: clean.
- [ ] **Step 2:** Commit and push (private repo, after the host-detail grep), run it with `gh workflow run client.yml`, watch with `gh run watch`. Expected: all three platform jobs green. This is the compile check for Tasks 1 to 3 if none ran locally.
- [ ] **Step 3:** Fix failures by matching upstream more closely, never by changing the patches' behaviour. Commit: `client: build the patched Moonlight in CI (M8)`.

### Task 5: "Get the app" on the LAN page

**Files:**
- Modify: `stack/web/static/index.html` (a section in the Devices card, above `pair-hint`), `stack/web/static/web.js` only if links are filled from data, `stack/web/web.py` (env `CLIENT_RELEASES_URL`, default `https://github.com/citizenjc/couchdogs/releases/latest`), `stack/.env.example` (commented `CLIENT_RELEASES_URL`)
- Test: `stack/tests/test_web.py`

Copy (fixed): heading "Get the app"; "Laptop, desktop or handheld: Moonlight for Couchdogs (Windows, macOS, Linux) opens straight into your home." linking `CLIENT_RELEASES_URL`; "Phone or tablet: Moonlight from the app store; it finds this machine by itself."

- [ ] **Step 1:** Failing tests: `test_get_the_app_links_the_releases_page` (page served with the default URL contains it in an `href`), `test_get_the_app_url_comes_from_the_environment` (set `CLIENT_RELEASES_URL=https://example.test/r`, page contains it, default absent).
- [ ] **Step 2:** Run `cd stack/tests && TMPDIR=/home/paseo/.tmp uv run --no-project --with pytest --with pillow --with pyyaml python -m pytest -q test_web.py`. Expected: the two new tests fail.
- [ ] **Step 3:** Implement: web.py substitutes the URL when serving `index.html` (same way it already serves the page; escape it as an attribute).
- [ ] **Step 4:** Full suite passes (baseline 1791 passed, 3 skipped, plus the new ones).
- [ ] **Step 5:** Commit: `web: link the Moonlight builds on the LAN page (M8)`.

### Task 6: Docs

**Files:**
- Modify: `client/moonlight-qt/README.md` (what it does, the two settings keys, local build, rebase on a new Moonlight tag: bump `PIN`, `apply.sh`, fix rejects, `format-patch` again, bump `-couchdogsN`), `README.md` (credits row: moonlight-qt, GPL-3.0, pinned tag; "Get the app" step; unsigned first-open note), `docs/architecture.md` (client row), `docs/roadmap.md` (M8 status), `docs/decisions/0039-moonlight-open-on-start.md` (Status: Accepted 2026-11-21), `docs/upstream-drafts/moonlight-open-on-start.md` (draft offer to upstream; not sent without the owner's OK)

- [ ] **Step 1:** Write them; `git grep -n '—'` on the changed files: none.
- [ ] **Step 2:** Host-detail grep from `AGENTS.local.md`: no match.
- [ ] **Step 3:** Commit: `docs: M8 client, credits and Get the app (M8)`.

---

## Checks that need the owner (after Task 4's release)

From the spec: the laptop (macOS) build opens straight into the Couchdogs home, leaving shows the host list, a second host is still reachable; the handheld (Linux AppImage added to Steam) the same; Windows if a machine is around. The orchestrator adds these to `local/tv-checks.md`.
