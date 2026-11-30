# Universal touch controls Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** In watch apps a one-finger swipe scrolls with a glide, a still hold then drag works sliders, and every touch menu offers Back.

**Architecture:** Recipes gain `touch: scroll | drag` (default from `store.kind`). The runner tells the screen's input daemon (`input.sock`) the front app's mode with every front send. The daemon's `Touch` class picks scroll or drag per gesture, and its worker loop ticks fast while a hold or glide is pending. The runner's menu gains a `back` item that sends one Escape tap to the same socket.

**Tech Stack:** Python 3 (stdlib only in the screen image), pytest.

**Spec:** `docs/superpowers/specs/2026-11-30-universal-touch-controls-design.md`

## Global Constraints

- Mode values are exactly `"scroll"` and `"drag"`. Datagram: `{"op":"touch-mode","mode":"scroll"}` (no `dev`).
- Recipe default: `scroll` when `store.kind == "watch"`, else `drag` (also with no `store`). The shell in front is `scroll`. A front with no recipe (including `VIEWER_APP`) is `drag`.
- A daemon starts in `drag`. A mode applies from the next finger down, never mid-gesture. A `touch-mode` that changes the mode stops every glide; an unchanged one does nothing (the runner repeats it every reconcile pass).
- Click versus scroll is decided only by the SLOP distance, as today. A tap is a click at the landing point in both modes. Two fingers scroll in both modes, unchanged. Drag mode is exactly today's behaviour.
- One-finger scroll uses the same scale and direction as the two-finger scroll (`SCROLL_STEP`, natural direction) through `Device.scroll_units`.
- Back menu item: `{"id":"back","text":"Back"}`, always first. Own screen: Back, Home, Close. Joined: Back, Leave, then Close when an app is in front. It sends Escape (vk 0x1B) down then up, one tap, to the input socket of the screen the menu was opened for.
- No new thread in the input daemon: XTest stays on the worker thread.
- Repo rules: no em dashes in docs or comments, comments say why, docs change in the same commit as the behaviour, no host details. Tests: `uv run --no-project --with pytest --with pyyaml --with tomlkit --with numpy --with jeepney pytest -q stack/tests`.

## Review Focus

1. A tap in scroll mode must stay a click at the landing point, even after a glide just ended. Test in Task 2 (`test_a_tap_after_a_glide_is_still_a_click`).
2. A finger landing during a glide stops it at once and that landing is a normal new gesture. Test in Task 3.
3. A finger held still past the hold time then lifted with no move is one click, not a press without release. Test in Task 2.
4. The runner's reconcile pass resends the mode every pass; it must not cut a glide short. Test in Task 3 (`test_an_unchanged_mode_keeps_the_glide`).
5. Back on a joined screen goes to that screen's socket, not the device's own. Test in Task 5.

---

### Task 1: Recipe `touch:` field

**Files:**
- Modify: `stack/runner/recipes.py` (KEYS, `Recipe` dataclass, parser near line 316)
- Test: `stack/tests/test_recipes.py`

**Interfaces:**
- Produces: `recipes.TOUCH_MODES = ("scroll", "drag")`; `Recipe.touch: str`, always one of them after parsing.

- [ ] **Step 1: Write the failing tests**

```python
def test_touch_defaults_from_the_store_kind():
    assert parse_one(store_recipe(kind="watch")).touch == "scroll"
    assert parse_one(store_recipe(kind="play")).touch == "drag"
    assert parse_one(plain_recipe()).touch == "drag"   # no store block

def test_touch_can_be_set():
    assert parse_one(store_recipe(kind="watch", touch="drag")).touch == "drag"

def test_touch_rejects_other_values():
    with pytest.raises(RecipeError):
        parse_one(store_recipe(kind="watch", touch="swipe"))
```

Use whatever helpers `test_recipes.py` already has for building a recipe dict and parsing it; the names above stand for those.

- [ ] **Step 2: Run, expect FAIL** (`pytest -q stack/tests/test_recipes.py -k touch`).
- [ ] **Step 3: Implement.** Add `"touch"` to `KEYS`, `TOUCH_MODES`, and `touch: str = "drag"` on `Recipe`. Parse with `_choice` when present, otherwise default from the parsed store's kind. Add a comment saying why watch apps scroll (Chromium does not scroll on a mouse drag).
- [ ] **Step 4: Run the whole suite, expect PASS.**
- [ ] **Step 5: Commit** "Recipes: touch: scroll | drag, defaulting from the store kind".

### Task 2: Input daemon, touch mode and one-finger scroll with a hold-to-drag

**Files:**
- Modify: `stack/images/screen/input.py` (module docstring op list, constants near line 68, `Input` op handlers, `Touch`)
- Test: `stack/tests/test_screen_input.py`

**Interfaces:**
- Produces: `Input.touch_mode: str` (starts `"drag"`); `Input._op_touch_mode(op)`; `Touch.tick(now: float) -> None` (called from `Input.tick` for every device); constants `HOLD_S = 0.4`.
- `Touch` takes its time from `Input.clock` (the same clock the spare-keycode code uses), so `FakeClock` drives it.

- [ ] **Step 1: Write the failing tests** (screen 1280x720 as in the existing touch tests; `feed` and `make` are the file's helpers):

```python
def test_touch_mode_starts_as_drag(inp):
    assert inp.touch_mode == "drag"

def test_touch_mode_takes_scroll_and_drag_only(inp):
    feed(inp, op="touch-mode", mode="scroll"); assert inp.touch_mode == "scroll"
    assert feed(inp, op="touch-mode", mode="swipe") in (False, None) or inp.touch_mode == "scroll"

def test_a_touch_mode_datagram_is_never_dropped():
    assert not screen_input.droppable(b'{"op":"touch-mode","mode":"scroll"}')

def test_scroll_mode_one_finger_swipe_scrolls_and_never_presses(x, clock):
    inp = make(x, clock=clock); feed(inp, op="touch-mode", mode="scroll")
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    x.calls.clear()
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.45)  # 5% up: one notch down
    assert ("button", 1, True) not in x.calls
    assert ("button", 5, True) in x.calls

def test_scroll_mode_tap_is_a_click_at_the_landing_point(x, clock):
    # same calls as today's drag-mode tap: move_abs(640, 360), button 1 down, up

def test_scroll_mode_hold_then_drag_presses_on_time(x, clock):
    inp = make(x, clock=clock); feed(inp, op="touch-mode", mode="scroll")
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    x.calls.clear(); clock.now += 0.41; inp.tick()
    assert x.calls == [("move_abs", 640, 360), ("button", 1, True)]
    x.calls.clear(); feed(inp, op="touch", id=1, event="move", x=0.7, y=0.5)
    assert x.calls == [("move_abs", 896, 360)]

def test_a_hold_then_lift_is_one_click(x, clock):
    # down, clock += 0.41, tick, up: exactly one ("button",1,True) and one ("button",1,False)

def test_a_mode_change_applies_from_the_next_gesture(x, clock):
    # down in drag mode, touch-mode scroll, move past SLOP: button 1 goes down (still a drag)

def test_drag_mode_is_unchanged(inp, x):
    # today's one-finger drag test, run with an explicit touch-mode drag first
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** `Touch.down` records the gesture's mode and the landing time. In scroll mode a move past SLOP starts a scroll (no button) and moves feed `scroll_units` like `_scroll`, using the one finger's movement. `Touch.tick(now)` presses the button at the landing point when the finger is still inside SLOP after `HOLD_S`. `Input.tick` calls it for every device. `_op_touch_mode` ignores anything but the two modes. Update the docstrings of `Touch` and the module op list.
- [ ] **Step 4: Run the whole suite, expect PASS.**
- [ ] **Step 5: Commit** "Input: one-finger swipe scrolls in scroll mode, a still hold starts a drag".

### Task 3: Input daemon, glide and the worker's short wait

**Files:**
- Modify: `stack/images/screen/input.py` (`Touch`, `Input.tick`, new `Input.wait_s`, `work_forever`)
- Test: `stack/tests/test_screen_input.py`

**Interfaces:**
- Consumes: Task 2's `Touch.tick(now)` and gesture mode.
- Produces: `Input.wait_s() -> float` (`GLIDE_STEP_S` while any device holds a pending hold or glide, else `WORKER_TICK_S`); `work_forever` uses it as the queue timeout. Constants: `GLIDE_STEP_S = 0.02`, `GLIDE_MAX_S = 1.0`, `GLIDE_HALF_LIFE_S = 0.25`, `GLIDE_MIN` (speed below which no glide starts or it stops; pick in notches per second, start at 2).

- [ ] **Step 1: Write the failing tests:**

```python
def test_a_fast_swipe_glides_after_the_lift(x, clock):
    # scroll mode; down; three moves 10 ms apart, 5% up each; up; clear calls
    # then tick every GLIDE_STEP_S for GLIDE_MAX_S: more ("button",5,True) presses arrive,
    # fewer per second over time, and none after GLIDE_MAX_S

def test_a_slow_lift_does_not_glide(x, clock):
    # same swipe, but the finger rests 0.2 s before the up: no presses after the up

def test_a_finger_landing_stops_the_glide(x, clock):
    # glide running; a new down; ticks give no more wheel presses;
    # lifting that finger without moving is a click at its landing point

def test_a_tap_after_a_glide_is_still_a_click(x, clock):

def test_a_changed_mode_stops_the_glide(x, clock):
    # glide running; touch-mode drag; ticks give no more wheel presses

def test_an_unchanged_mode_keeps_the_glide(x, clock):
    # glide running; touch-mode scroll again; ticks still give wheel presses

def test_wait_is_short_only_while_something_is_due(x, clock):
    # idle: WORKER_TICK_S; during a hold or a glide: GLIDE_STEP_S; after: WORKER_TICK_S
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** Track the finger's recent speed over the last moves (about 100 ms). On a scroll-mode up above `GLIDE_MIN`, keep the speed and let `Touch.tick` send `speed * dt` units, halving every `GLIDE_HALF_LIFE_S`, until below `GLIDE_MIN` or `GLIDE_MAX_S` passed. A finger down, a release, or a mode change ends it.
- [ ] **Step 4: Run the whole suite, expect PASS.**
- [ ] **Step 5: Commit** "Input: a swipe keeps gliding after the finger lifts".

### Task 4: The runner tells the daemon the front's touch mode

**Files:**
- Modify: `stack/runner/runner.py` (`Runner.__init__` new `input_socket: Path | None = None`, `_send_front`), `stack/runner/api.py:840`, `stack/runner/screens.py:1281`
- Test: `stack/tests/test_runner.py`

**Interfaces:**
- Consumes: Task 1's `Recipe.touch`.
- Produces: `Runner.touch_mode() -> str` (the mode for the current front, per Global Constraints); `_send_front` sends `{"op":"touch-mode","mode":...}` to `input_socket` after padd, never blocking (non-blocking datagram socket, an `OSError` is one log line, like `Screens.notify`). The TV runner gets `TV_RUN_DIR/input.sock` (env `TV_RUN_DIR` wins); a device runner gets `<root>/<device>/run/input.sock`, the same paths `type_into` uses.

- [ ] **Step 1: Write the failing tests** (bind a real `AF_UNIX` datagram socket in `tmp_path` and read what arrives):

```python
def test_the_shell_in_front_is_scroll(...):          # runner start -> "scroll"
def test_a_watch_app_in_front_is_scroll(...):        # launch a kind: watch recipe -> "scroll"
def test_a_play_app_in_front_is_drag(...):           # launch a kind: play recipe -> "drag"
def test_the_mode_follows_home(...):                 # play app, go_home -> "scroll"
def test_no_input_socket_sends_nothing_and_does_not_fail(...)
def test_a_missing_daemon_is_not_an_error(...):      # path with nobody bound
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** as in Interfaces. Share the socket-path rule with `type_into` rather than writing it twice.
- [ ] **Step 4: Run the whole suite, expect PASS.**
- [ ] **Step 5: Commit** "Runner: tell the screen's input daemon the front app's touch mode".

### Task 5: Back in the touch menus, ADR and docs

**Files:**
- Modify: `stack/runner/screens.py` (`MENU_IDS`, `menu()` near 700-770), `stack/images/screen/overlay.py:89` (`MENU_IDS`, the "runner sends at most two" comment)
- Create: `docs/decisions/0049-touch-scroll-mode-and-back.md`
- Modify: `docs/using.md:23`, `docs/decisions/0028-touch-mouse-keyboard-through-xtest.md` and `0048-touch-menu-badge.md` (one line each: "Amended by ADR 0049")
- Test: `stack/tests/test_runner_screens.py`, `stack/tests/test_overlay.py`

**Interfaces:**
- Consumes: the input-socket path rule from Task 4.

- [ ] **Step 1: Write the failing tests:**

```python
def test_touch_menu_on_its_own_screen_offers_back_home_and_close(...):
    # items == [{"id":"back","text":"Back"}, {"id":"home",...}, {"id":"close",...}]
def test_joined_menu_offers_back_leave_and_close(...):
def test_joined_menu_on_the_shell_offers_back_and_leave(...):
def test_menu_back_sends_one_escape_tap_to_that_screen(...):
    # datagrams received on the menu screen's socket:
    # [{"op":"key","vk":27,"down":true,...}, {"op":"key","vk":27,"down":false,...}]
    # nothing on the device's own socket when joined; the pill gets {"op":"clear"}
def test_menu_back_without_a_note_does_nothing_but_clear(...)
# test_overlay.py:
def test_the_touch_menu_takes_back_home_then_close():
```

Update the existing menu tests that assert the old two-item lists.

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** `back` uses the menu's note to find the screen (the same note Close uses), so Back goes where the menu was opened. Send the two key datagrams with the `type_into` path and dev name. Write ADR 0049 (about 15 lines: context, decision, consequences) covering the touch mode, the glide, the hold, and Back. Update `docs/using.md` with swipe, hold-then-drag and Back.
- [ ] **Step 4: Run the whole suite, expect PASS.** Also run the leak grep from `AGENTS.local.md`, expect exit 1.
- [ ] **Step 5: Commit** "Touch menus: Back sends the remote's Back key (ADR 0049)".

### Task 6: Roll out and check on the TV (needs the owner's go)

- [ ] **Step 1:** Push the branch, open a PR, wait for CI, merge.
- [ ] **Step 2:** With the owner's go, roll out the runner and screen images per `AGENTS.local.md` (stop TV apps first).
- [ ] **Step 3:** Check from SSH: start RTP Play on the TV screen and confirm the runner log or the input daemon shows mode `scroll`, and `drag` for ES-DE.
- [ ] **Step 4:** Add the phone checks to `local/tv-checks.md` (swipe and glide in RTP Play, YouTube Music, Plex; seek bar by hold-then-drag; Back in the badge menu and the join menu; ES-DE drag unchanged), log the rollout in `local/history.md`.
- [ ] **Step 5:** Copy `stack/runner/recipes.py` to the store repo's `vendor/recipes.py` in a small store PR, so the store accepts `touch:`.
