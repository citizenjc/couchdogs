# M6c step 3: shared screens, Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A screen others have joined says who joined, joined devices can go Home or quit on it under a household setting (everyone / the starter / ask the starter), and opening an app that runs on another screen offers "Join <screen>" or "Start my own".

**Architecture:** The runner keeps the household setting in a small JSON file on its own volume and decides every shared-screen action. Messages over a running app ("Handheld joined", the "ask the starter" prompt) are drawn by a tiny GTK3 overlay in the screen container, tagged `STEAM_OVERLAY` so Gamescope draws it over the app in front without taking focus (ADR 0019). padd answers a prompt: while one is up on a screen, A and B from the starter's pads go to the runner instead of the app.

**Tech Stack:** Python 3 stdlib (runner, padd, shell backend), Python 3 + GTK3 through PyGObject (overlay), plain JS (shell page), compose.

**Spec:** `docs/superpowers/specs/2026-11-14-own-core-design.md` section 3 ("Join or own copy") and section 4 ("Shared screens"); ADR 0019 (Proposed, my call). Owner, 2026-11-16: "continue milestones, autonomously until tomorrow morning"; the calls below are mine.

## Design notes (my calls)

- **Starter, members, controller.** A shared screen's starter is its own device: the TV for `tv`, device D for D's screen. Members are the devices that joined it, in join order (devices that joined the TV; the TV when it watches D). The controller is the starter while it is present, else the first member. The TV is always present; a device is present while its stream is open (not released). With `starter` and `ask`, only the controller may go Home or quit on the screen directly.
- **How a member acts.** Guide on a joined pad keeps taking only that device home (spec, always true). From its own home the member opens Options on the joined screen's tile: "Home on <screen>" and "Quit <app> on <screen>". No new pad gesture: Steam's long-hold Home and Dolphin's combos stay as they are.
- **Ask.** The prompt "<member> wants to quit <app>" / "to go Home" shows over the shared screen for 20 s; A allows, B or the timeout refuses. Only pads whose home is that screen answer (the starter's). The member's home shows "Asked <starter>…" and then the outcome for 10 s.
- **Who joined.** A toast "<name> joined" / "<name> left" over the shared screen for 4 s, and the shared screen's home lists its members ("With: Handheld").
- **The setting** lives on the TV: Options, "Shared screens", cycling Everyone / The starter / Ask the starter. Saved in the runner's state volume, read at start; an unreadable or unknown value falls back to `everyone` and logs. A host without a TV keeps the default.
- **Join or Start my own.** An app running on another screen answers a launch with 409 and a `busy` block. "Join <screen>" is offered when that join exists today (a device joining the TV, the TV joining a device). "Start my own" only for `copies: many`. A device-to-device join is out of scope (the card says where the app runs and offers what it can).
- **Out of scope:** device-to-device joins; approval to join; moving a running app between screens.

## Global Constraints

- Setting key `shared_control`, values exactly `everyone` (default), `starter`, `ask`. File `/state/settings.json` in a new named volume `runner-state` mounted at `/state` on the runner; written atomically (temp file + rename).
- Overlay command in the screen image: `couchdogs-overlay toast <text> <seconds>`, `couchdogs-overlay prompt <text> <seconds>`, `couchdogs-overlay clear`. One overlay per screen: a new one replaces the old (pid file `$XDG_RUNTIME_DIR/couchdogs-overlay.pid`). Text is argv, never a shell string. The window is full screen, RGBA (depth 32), tagged `STEAM_OVERLAY` 32c = 1; the box sits bottom right. Toast 4 s, prompt 20 s.
- Runner endpoints (internal API, TV route bare, device route `/screens/<device>/...`): `GET .../home` gains `"members": [{"screen", "title"}]`, `"shared_control"` (TV only), and `"ask": {"screen", "action", "state"}|null` with state `waiting|allowed|refused`; join entries gain `"front_title": str|null`. `POST /settings {"shared_control": v}` TV only (device route 404). `POST .../shared {"screen": S, "action": "home"|"quit"}`: 200 done, 202 asked, 403 not allowed (message names the controller), 409 not a member of S. `POST /answer {"screen", "id", "yes"}` from padd.
- Launch refusal: 409 `{"error": str, "busy": {"screen": S, "title": str, "join": bool, "own": bool}}`; `POST .../launch {"app_id", "own": true}` starts a second copy (only for `copies: many`).
- padd: `POST /prompt {"screen": S, "id": int}` / `{"screen": S, "id": null}`; while set, button edges A and B from reals with `home == S` post `/answer` once per prompt and are sent released to the app.
- Docs move with code: `docs/architecture.md`, `docs/roadmap.md`, the design spec's section 4, ADR 0019, `stack/images/README.md` if the build changes. No em dashes. Every container keeps a memory limit. Shell clean under shellcheck.

## Review Focus

- The starter's device disconnects while a member asks: the controller is now the member, so its action runs without a prompt; a prompt already up is cleared, not left on screen (Task 3).
- Two asks at once on one screen, or an ask while a prompt is up: the second gets 409 "already asking", one prompt only (Task 3).
- The overlay command fails (old screen image without it, X not ready): the action itself still runs or is refused as the setting says; a log line, no 500 (Tasks 2, 3).
- A pad's A held down when the prompt appears: only a new press answers (edge, not level) (Task 4).
- A settings file with junk, or written by hand with a bad value: the runner starts with `everyone` and says so (Task 2).

---

### Task 1: Overlay in the screen image

**Files:** Create `stack/images/screen/overlay.py`. Modify `stack/images/screen/Dockerfile` (packages `gtk3 python3-gobject`; install as `/usr/local/bin/couchdogs-overlay`). Test `stack/tests/test_overlay.py`.

**Produces:** the command in Global Constraints. `toast` and `prompt` fork a detached child that draws and exits after the seconds; the parent returns at once (the runner calls it through `docker exec`).

- [ ] Tests (GTK not imported in tests: drawing lives behind a function the tests replace): argv parsing (`toast` needs text and a positive number up to 60; anything else exits 2 without drawing); a second call replaces the first (pid file read, old pid sent SIGTERM, new pid written); `clear` stops the current one and removes the pid file; a stale pid file (no such process) is ignored.
- [ ] Implement. Window: `Gtk.Window` full screen at the root size, RGBA visual, app-paintable, draws only the box (rounded, warm white `#f4efe6` text on charcoal at 90% opacity, matching the shell). After realize, `xprop -id <xid> -f STEAM_OVERLAY 32c -set STEAM_OVERLAY 1`. Prompt shows two key chips "A Yes" and "B No" under the text. Commit.

### Task 2: Runner: setting, members, who joined

**Files:** Create `stack/runner/settings.py`. Modify `stack/runner/screens.py`, `stack/runner/runner.py`, `stack/runner/api.py`, `stack/compose.yml` (volume `runner-state`). Tests `stack/tests/test_settings.py`, `test_runner_screens.py`, `test_runner_api.py`.

**Produces:** `Settings(path) .shared_control -> str`, `.set_shared_control(v) -> None` (ValueError on a bad value); `Screens.members(screen) -> list[str]`, `Screens.controller(screen) -> str`, `Screens.toast(screen, text) -> None` (never raises; logs). `Runner.front_title() -> str | None`.

- [ ] Tests: settings default, round trip, junk file and bad value fall back to `everyone`; members in join order for `tv`, `["tv"]` for a watched device; controller is the starter, then the first member after the starter's release; a join and a leave each send one toast to the shared screen's container with the member's name; a failing exec logs and the join still succeeds; `/home` fields; `POST /settings` TV only, 400 on a bad value.
- [ ] Implement. Toast exec: `docker exec` detached into `couchdogs-screen-tv` or `couchdogs-screen-<device>`. Names: the device's `couchdogs.name` label (M6c2's), the TV is "The TV". Commit with the architecture and compose changes.

### Task 3: Runner: shared actions and asking

**Files:** Modify `stack/runner/screens.py`, `stack/runner/api.py`, `stack/runner/runner.py` (`_launch` busy, `own`). Tests `test_runner_screens.py`, `test_runner_api.py`, `test_runner.py`.

**Produces:** `Screens.shared(member, screen, action) -> dict`, `Screens.answer(screen, id, yes) -> None`; `RunnerBusy(RunnerError)` with `.busy: dict`; `Runner.launch(app_id, confirm_stop=False, own=False)`.

- [ ] Tests: the three settings for a member and for the controller; quit stops the front app (the viewer counts: quit on a TV that watches a device brings the TV home); ask posts `/prompt` to padd and runs the overlay prompt, `yes` runs the action and clears both, `no` and 20 s refuse and clear; a second ask while one is up is 409; the starter's release during an ask clears the prompt; the member's `ask` field and its 10 s expiry; busy for `copies: one` elsewhere (join true for a device asking about the TV and the TV asking about a device with a picture, false device to device), busy for `copies: many` without `own`, second copy with `own`.
- [ ] Implement (ask timeouts on the existing reconcile pass, no extra thread per ask); commit.

### Task 4: padd answers a prompt

**Files:** Modify `stack/padd/router.py`, `stack/padd/padd.py`. Tests `stack/tests/test_padd_router.py`, `test_padd_remote.py`.

**Produces:** `Router.set_prompt(screen: str, prompt_id: int | None)`, callback `on_answer(screen, prompt_id, yes)`.

- [ ] Tests: A press from a pad with `home == S` answers yes once, B no; held A at prompt start does not answer until released and pressed again; pads of other homes pass A and B through; while the prompt is up the starter's A and B reach the app released; clearing restores pass-through.
- [ ] Implement; `/prompt` route; answers posted to the runner on a job (never under the router lock). Commit.

### Task 5: Shell: setting, members, member actions, busy card

**Files:** Modify `stack/shell/server.py`, `stack/shell/web/` (page script and styles). Tests `stack/tests/test_shell_server.py`.

- [ ] Backend: `/api/settings` (TV), `/api/shared`, `launch` passes `own` and relays 409 `busy` unchanged; tests for each and that runner refusals keep mapping to 400.
- [ ] Page: TV Options gets "Shared screens: <value>" (A cycles); header shows "With: <names>" when members exist; a joined screen's tile Options lists "Home on <screen>" and "Quit <front_title> on <screen>"; the ask line ("Asked <starter>…", then the outcome); the busy card with "Join <screen>" (calls the existing join), "Start my own" (launch with `own`), and Close. Text set with `textContent` only. Commit with the docs: architecture, roadmap (M6c done when rolled out), spec section 4 pointer to the calls above, ADR 0019.
