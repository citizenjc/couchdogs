# M6c step 2: the TV joins a device's screen, Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The TV's home lists the device screens that have a picture ("Join <device name>"); A shows that screen on the TV with its sound, the TV's pads become players there, and Guide on a TV pad brings the TV back to its own home.

**Architecture:** A viewer container (ADR 0018: a GStreamer pipeline in `couchdogs-viewer:local`) runs on the TV's screen like an app, with the device's PipeWire socket mounted read-only, and is put in front. Whether the TV watches a device is read from Docker (the viewer's `couchdogs.watch` label), so a runner restart converges. padd gets `"tv": <device>` in the joins map and routes the TV's pads to that device's front as guests. Nothing is encoded: the viewer reads raw frames on the same machine.

**Tech Stack:** Python 3 stdlib (runner, padd, shell backend), bash + GStreamer (viewer), C++20 (server: device name), plain JS (shell page), compose (build profile).

**Spec:** `docs/superpowers/specs/2026-11-14-own-core-design.md` section 5 (the TV joining a remote screen uses a viewer app in the TV's Gamescope); ADR 0018 (Proposed, my call). Owner, 2026-11-16: "continue milestones, autonomously until tomorrow morning"; the calls below are mine.

## Design notes (my calls)

- **The viewer is an app on the TV.** App id `watch`, container `couchdogs-tv-watch`, labels like an app's (`couchdogs.screen=tv`, `couchdogs.app=watch`, `couchdogs.appid`, `couchdogs.started`) plus `couchdogs.watch=<device>`. So the existing machinery covers it: window tagging, cleanup of an exited container, Home when the front app is gone, the budget sum. One viewer at a time; joining another device replaces it.
- **Its start skips the budget check** (fixed 256 MB, a viewer must not ask to stop the game it would show); it counts toward the budget for later launches.
- **Leaving.** TV Home (Guide on a TV pad, the page's Back) shows the shell and removes the viewer. The device screen stopping ends the pipeline, the container exits, the existing reconcile brings the TV home.
- **No idle stop of a watched screen**: its deadline is pushed while the TV watches it.
- **No cycles.** The TV cannot join a device that has joined the TV, and a device cannot join the TV while the TV watches it: both 409.
- **Chains.** A device B that joined the TV while the TV watches X: B's stream shows the TV (which shows X) and B's pads go to X's front. One level only; the cycle rule keeps it finite.
- **Names.** The server sends the paired client's name in `POST /screens`; the runner keeps it as the screen container's `couchdogs.name` label (set at create; a reused screen keeps its first name). No name: "Device" plus the id's last 4 characters.
- **Picture size.** The viewer letterboxes to the TV screen's root size (`videoscale add-borders=true`); the spike's offset picture came from drawing at the source size. Resizing the device screen to the TV's mode is left for later.
- **Out of scope:** the shared-screen setting, "who joined" and "Join or Start my own" (c3); device-to-device joins.

## Global Constraints

- Viewer image `couchdogs-viewer:local`, built from `stack/images/viewer/` on `couchdogs-base:local` (compose service `viewer-image`, profile `build`); container memory 256 MB, swap equal.
- Viewer env: `WATCH_PIPEWIRE=/run/watch/pipewire-0`, `DISPLAY=:0`, `XDG_RUNTIME_DIR=/run/couchdogs`, `PULSE_SERVER=unix:/run/couchdogs/pulse/native`. Mount: volume `couchdogs-screens` subpath `<device>/run` at `/run/watch`, read-only, plus `screen_mounts("tv")`.
- Pipeline (from the spike): video `pipewiresrc target-object=gamescope always-copy=true`, audio `pipewiresrc target-object=couchdogs stream-properties="props,stream.capture.sink=true"` to `pulsesink`.
- Runner TV endpoints: `GET /home` gains `"join": [{"screen": "<device>", "title": "<name>"}]` and `"joined": "<device>"|null`; `POST /join {"screen": "<device>"}` → the TV's home state; 404 for a device with no screen, 409 for a screen without a picture or a cycle.
- `POST /screens` accepts an optional `"name"`: a string, stripped, at most 64 characters, control characters removed; anything else is ignored, not an error.
- padd: the joins map may carry `"tv": "<device>"`; device ids match `^d[0-9a-f]{12}$`.
- Recipe id `watch` is reserved: a recipe with that id is an error in the errors line.
- Docs move with code: `docs/architecture.md` (runner, padd, server, shell rows; viewer row), `docs/roadmap.md`, `stack/images/README.md` build order, ADR 0018.
- Every container keeps a memory limit; no em dashes in docs; shell scripts shellcheck clean.

## Review Focus

- The watched device's screen stops (idle, crash, GPU reset): the viewer exits and the TV returns to its home within a pass; padd's map drops `"tv"` (Task 2).
- Runner restart while the TV watches: `joined` and padd's `"tv"` entry come back from the viewer's label (Task 2).
- A device joined to the TV while the TV watches another: its pads reach the watched device's front, no player number clash with that device's own pad (Task 3).
- The viewer image missing on the host: join answers an error, the TV stays on its home, no half-made container left (Task 2).
- A hostile or odd client name (quotes, newlines, 500 characters): the label is clean and the page shows it as text (Tasks 2, 4, 5).

---

### Task 1: Viewer image

**Files:** Create `stack/images/viewer/Dockerfile`, `stack/images/viewer/view.sh`. Modify `stack/compose.yml` (`viewer-image`), `stack/images/README.md`. Test `stack/tests/test_viewer_script.py`.

**Produces:** an image whose command is `view.sh`: waits (at most 10 s) for the TV's X root size via `xwininfo -root`, then execs `gst-launch-1.0` with the two pipelines above, video scaled with borders to that size into `ximagesink sync=false`.

- [ ] Tests (fake `xwininfo` and `gst-launch-1.0` on PATH that print their argv): the pipeline carries `width=1920,height=1080` from a fake root of 1920x1080; `PIPEWIRE_REMOTE` is `WATCH_PIPEWIRE`; no root size within the wait exits non-zero without starting gst; `WATCH_PIPEWIRE` unset exits non-zero.
- [ ] Implement (Fedora packages as the spike: `gstreamer1-plugins-base gstreamer1-plugins-good pipewire-gstreamer xwininfo`); shellcheck; commit.

### Task 2: Runner: the TV watches a device

**Files:** Create `stack/runner/viewer.py` (`viewer_spec(device, appid, env) -> (name, body)`). Modify `stack/runner/runner.py` (`watch`, `watching`, Home removes the viewer), `stack/runner/screens.py` (`tv_home`, `tv_join`, cycle checks, names, idle push, joins map), `stack/runner/api.py`, `stack/runner/recipes.py` (reserved id). Tests `stack/tests/test_runner_screens.py`, `test_runner.py`, `test_runner_api.py`, `test_recipes.py`.

**Produces:** `Runner.watch(device: str) -> dict` (TV state), `Runner.watching() -> str | None`; `Screens(..., tv: Runner | None = None)`, `Screens.tv_home() -> dict`, `Screens.tv_join(device) -> dict`; padd map `{"<device>": "tv", "tv": "<device>"}`.

- [ ] Tests: `viewer_spec` body (image, 256 MB both, labels incl. `couchdogs.watch`, the read-only subpath mount, env); TV home lists a live device with a picture under its name label, not one without a picture, not one joined to the TV; fallback title "Device beef" for `d00000000beef`; `tv_join` starts the viewer and puts it in front (baselayer = its appid), `joined` = device; a second `tv_join` of another device replaces the viewer; 404 unknown device; 409 no picture; 409 cycle both ways; TV Home shows the shell and removes the viewer; an exited viewer brings the TV home (existing reconcile path); `watching()` comes from Docker after a new Runner is built; the watched screen's idle deadline is pushed; padd gets `"tv"` in the map; `POST /screens` with `name` sets the label, a bad name is dropped; recipe id `watch` is an error; create failure (image missing) leaves no container and the TV on home.
- [ ] Implement (share the appid choice with `_launch`; the viewer is created under the budget lock without the room check); run `pytest tests/test_runner*.py tests/test_recipes.py`; commit.

### Task 3: padd follows the TV's join

**Files:** Modify `stack/padd/router.py`. Test `stack/tests/test_padd_remote.py`.

**Consumes:** Task 2's map.

- [ ] Tests: with `{"tv": X}` the TV's pad routes to X's front as a guest (X's own pad keeps player 1, the TV pad takes the next free); X's own pad waking later gets its number back (the c1 renumber, now on X); Guide on the TV pad calls go_home("tv"); dropping `"tv"` puts the TV pad back on the TV's front as its own number; B joined to the TV while the TV watches X: B's pad goes to X; a map naming a malformed device is ignored.
- [ ] Implement (generalise `JOINABLE` targets to `"tv"` or a device id; resolve one chain level); run `pytest tests/test_padd_*.py`; commit.

### Task 4: Server sends the device name

**Files:** Modify `stack/server/src/runner_client.{hpp,cpp}` (`open_screen(device, width, height, fps, name)`), `session_manager.{hpp,cpp}` (the launch request carries the paired client's name), `http.cpp` (look the name up where the device id is made), fakes in `stack/server/tests/`.

- [ ] Tests: the HTTP client's `/screens` body has `name` (escaped by the JSON writer); the session passes the paired name; reopen paths pass the same name.
- [ ] Implement; run `cxx-test.sh`; commit.

### Task 5: Shell page and docs

**Files:** Modify `stack/shell/web/shell.js` (device tiles on the TV use a device icon), add `stack/shell/web/icons/join-device.svg`; docs `docs/architecture.md`, `docs/roadmap.md`, ADR 0018 (base image), the spec line on the viewer. Test `stack/tests/test_shell_server.py`.

- [ ] Tests: `/api/join {"screen": "d00000000beef"}` forwards to the runner's TV `/join`; a 409 shows its message.
- [ ] Page: the TV's join tiles read "Join" over the device name (text, never HTML).
- [ ] Docs; full Python suite and `cxx-test.sh`; commit; push. Then a host check script (throwaway screens, TV untouched) and a rollout script, not run without the owner's OK.
