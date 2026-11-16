# M6c step 1: a device joins the TV, Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A remote device on its own screen picks "Join the TV" in its shell: it then sees and hears the TV, its pad is another player on the TV, and Guide on that pad takes only that device back to its own home.

**Architecture:** The runner owns who joined what (`joins: device -> "tv"`). It tells padd the full join state (padd moves that device's pads to the TV screen as extra players), and the server asks the runner once a second which screen each streaming device should see, swapping the stream's capture when the answer changes (the GPU-reset recovery path already rebuilds captures; the encoder already rebuilds on a new frame size). The TV's PipeWire socket reaches the server through a read-only mount of the `tv-run` volume.

**Tech Stack:** Python 3 stdlib (runner, padd, shell backend), C++20 (server), plain JS (shell page), compose.

**Spec:** `docs/superpowers/specs/2026-11-14-own-core-design.md` section 5 ("'Join the TV' in that shell switches the stream's source to the TV screen's PipeWire node and makes the device's pad a TV player through padd") and section 4 ("Guide on a joined device takes only that device back to its own home (it leaves the shared screen, the game goes on)"; default "Everyone controls"). Owner, 2026-11-16: "continue milestones, autonomously until tomorrow morning"; the calls below are mine.

## Design notes (my calls)

- **M6c in three steps.** c1 (this plan): a device joins the TV. c2: the TV joins a device's screen (a viewer app in the TV's Gamescope). c3: the shared-screen setting (everyone / starter / ask), "who joined" on the shared screen, and "Join or Start my own" for `copies: one` apps.
- **Runner is the authority, the others reconcile.** padd gets the whole join map on every change and with the runner's per-second `/front` sync, and the server polls `GET /screens/<device>/source` once a second per streaming device. Either side restarting converges within a second; no new push channel into the server (it is on the host network, the runner on the compose bridge).
- **Leaving.** Guide on a joined pad goes Home on the pad's *own* screen (the device's), and the runner's device Home clears that device's join. Releasing a device's screen (disconnect) clears its join too, so a reconnect lands on its own home.
- **Players.** A joined pad takes the lowest free player number on the TV; back on its own screen it is `pad + 1` again. Rumble follows the real pad, not the container's screen.
- **Everyone controls** (spec default): a joined pad drives whatever is in front on the TV, the TV's shell included.
- **Out of scope:** the TV joining a device (c2), the shared-screen setting and "who joined" (c3), joining another device's screen (c2 builds the viewer; device-to-device comes with c3's join list).

## Global Constraints

- Join target in c1: only `"tv"`. Any other target answers 400 `{"error": "unknown screen"}`.
- Runner endpoints (device paths under the existing `SCREEN_PATH` routing): `POST /screens/<device>/join {"screen":"tv"}` → the device's home state; `GET /screens/<device>/source` → `{"screen": "tv"|<device>, "pipewire": <path>}`; 404 for a device with no open screen.
- `GET /screens/<device>/home` gains `"join": [{"screen": "tv", "title": "TV"}]` and `"joined": "tv"` or `null`. The TV's `/home` is unchanged.
- TV PipeWire path as the server sees it: `/run/couchdogs-tv/pipewire-0` (compose: `tv-run:/run/couchdogs-tv:ro` on `server`).
- padd: `POST /joins {"joins": {"<device>": "tv"}}`, the whole map, idempotent.
- Server: `Settings::source_poll` = 1 s; a runner that does not answer leaves the source as it is.
- Shell: `POST /api/join {"screen": "tv"}`.
- Docs move with code: `docs/architecture.md` rows for runner, padd, server and shell; roadmap M6 status.
- Every container keeps its memory limit; no em dashes in docs; never log a PIN, cert or key.

## Review Focus

- A device that joins and then disconnects: its pads leave the TV, its join is cleared, its own screen is released as before (Task 1 + Task 2 tests).
- The TV's own pad 1 and a joined pad: no player number collision (Task 2).
- Guide on a joined pad: only that device goes home; the TV's front app is untouched (Task 2).
- Runner restart while a device is joined: padd and server fall back to the device's own screen within a second (Tasks 1 to 3: full-state sync and the source poll).
- A source swap to a screen of another size: the stream goes on (encoder rebuilds; Task 3 asserts an IDR after the swap).

---

### Task 1: Runner join state

**Files:** Modify `stack/runner/screens.py`, `stack/runner/api.py`, `stack/runner/runner.py` (padd sync). Test `stack/tests/test_runner_screens.py`, `stack/tests/test_runner_api.py`.

**Produces:** `Screens.join(device, screen) -> dict` (home state), `Screens.source(device) -> {"screen", "pipewire"}`, joins cleared by device `go_home` and `release`; padd client `joins(map)`.

- [ ] Tests: join then source answers the TV path; source of an unjoined device answers its own path; join of `"d000000000001"` target answers 400; join/source of an unknown device 404; device home clears the join; release clears the join; padd receives the whole map on join, leave and in the periodic sync; device home state carries `join` and `joined`; TV home has neither.
- [ ] Implement; run `pytest tests/test_runner_screens.py tests/test_runner_api.py`; commit.

### Task 2: padd moves joined pads

**Files:** Modify `stack/padd/router.py`, `stack/padd/padd.py`. Test `stack/tests/test_padd_remote.py`.

**Consumes:** Task 1's `/joins` payload.

- [ ] Tests: a remote pad of a joined device routes to the TV's front with the lowest free TV player number (TV pad 1 present → joined pad is 2); leaving the join puts it back on its screen as `pad + 1`; Guide on a joined pad calls go_home for the device, not the TV; rumble from the TV container's joined pad goes to that device's pad; a device's `leave` while joined removes its pad from the TV; `/joins` with the same map twice changes nothing.
- [ ] Implement (`_Real.home` = the screen it arrived on; a move = unplug from the old front, plug into the new one at rest); run `pytest tests/test_padd_*.py`; commit.

### Task 3: Server swaps the capture

**Files:** Modify `stack/server/src/runner_client.{hpp,cpp}` (`std::optional<ScreenInfo> source(const std::string &device)`), `stream.{hpp,cpp}` (`void switch_source(const std::string &pipewire_socket)`; recovery uses the current source), `session_manager.{hpp,cpp}` (`Settings::source_poll`, the poll on the screen worker), `stack/compose.yml` (server mounts `tv-run` read-only). Tests in `stack/server/tests/test_stream.cpp`, `test_sessions.cpp`, fakes as needed.

- [ ] Tests: `switch_source` to a new socket builds new captures on that socket and the next frame is an IDR; the same socket is a no-op; a lost source after a switch recovers on the switched socket; the session poll switches a running stream when the fake runner's source changes and leaves it when the runner errors.
- [ ] Implement; run `cxx-test.sh`; commit.

### Task 4: Shell tile and docs

**Files:** Modify `stack/shell/server.py` (`POST /api/join`), `stack/shell/web/shell.js`, `shell.css` if needed. Test `stack/tests/test_shell_server.py`. Docs: `docs/architecture.md`, `docs/roadmap.md`.

- [ ] Tests: `/api/join` forwards to the runner's `/join` and answers its state; `/api/home` passes `join` and `joined` through.
- [ ] Page: when `home.join` is present, a first tile "Join the TV" (TV icon, title "TV"); A posts `/api/join`. Nothing on the TV's shell.
- [ ] Docs; full Python suite and `cxx-test.sh`; commit; push.
