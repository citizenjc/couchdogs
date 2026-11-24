# Join ring menu Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A tap or left click on the join ring in a joined device's stream opens a pill menu (Leave, Close <App>); a tap on an item does it.

**Architecture:** The device screen's overlay daemon draws the menu as a new pill state and writes its item boxes into the notice frame file (v2). The server, which already blends that file into the device's stream (ADR 0036) and sees the device's mouse and touch, hit-tests taps against the ring and the item boxes, eats the hits, and calls the runner. The runner builds the menu (it knows the joined screen and its front app) and carries out Leave (its existing Home path) or Close.

**Tech Stack:** Python 3 + pycairo (overlay, runner), C++20 (server), pytest, ctest.

**Spec:** `docs/superpowers/specs/2026-11-24-join-marker-menu-design.md`

## Global Constraints

- Only a joined device's own stream has the menu. A device on its own screen, the TV and pads are unchanged.
- The menu is drawn by `overlay.py` from `pill.py` constants: exactly the logo block (`pill.tab_box()`), same radius (`pill.LOGO_R`), track (`pill.TRACK`), font fitting (`fit_words`). No drawing code in the server.
- Items: `leave` always first, text `Leave`; `close` only when the joined screen has an app in front (not the viewer), text `Close <title>`. At most 2 items for now, frame format allows up to 4.
- Menu op: `{"op": "menu", "items": [{"id": "leave", "text": "Leave"}, {"id": "close", "text": "Close YouTube"}], "seconds": 6}`. Item ids allowed: `leave`, `close`. Item text 1 to 40 characters.
- Frame v2: magic `CDNOTE02`, same 40-byte header and pixels as `CDNOTE01`, then a `u32` item count (0..4) and per item 32 bytes: `id` 16 bytes ASCII zero-padded, `i32 x, i32 y, u32 w, u32 h` in root coordinates, little-endian like the header. The server still reads `CDNOTE01` (no items).
- A tap or click that hits nothing of ours reaches the app unchanged. A hit eats the press and its release (and a finger's moves) so the app never sees half a click.
- No runner call on the server's control thread (ENet keeps serving).
- Runner endpoint: `POST /screens/<device>/menu` with `{}` (open), `{"item": "leave"|"close"|"dismiss"}`.
- No em dashes in docs. Docs move with code. Commits without Claude attribution lines.

## Review Focus

1. A device on its own screen tapping the top left corner where a ring would be: must reach the app (Task 4 test `own_screen_tap_passes`).
2. The release of an eaten press arriving after the menu frame changed or vanished: still eaten (Task 4 test `eaten_release_stays_eaten`).
3. Menu expired (overlay unpublished the file) then a tap on the old item spot: reaches the app (Task 2 `no_file_no_items`, Task 4 `expired_menu_passes`).
4. The joined screen's app closed or changed between opening the menu and tapping Close: only the app named at open is stopped, if still running; otherwise just clear (Task 3 `close_after_app_changed`).
5. Stream size differs from the device screen's root (1280x720 stream, 1920x1080 root): item boxes scale like the pixels (Task 2 `items_scale_with_frame`).

---

### Task 1: Overlay `menu` state and frame v2

**Files:**
- Modify: `stack/images/screen/overlay.py`
- Test: `stack/tests/test_overlay.py`

**Interfaces:**
- Produces: `message("menu", seconds=6, items=[...])`; `Notice.items: tuple[tuple[str, str], ...]`; `menu_boxes(notice, w, h) -> list[tuple[str, int, int, int, int]]` (id, x, y, w, h in root px); `encode_frame(..., items=())` writes `CDNOTE02`; `decode_frame` returns `"items"`. CLI: `couchdogs-overlay menu leave=Leave close="Close YouTube"` optional, builder's call.

- [ ] **Step 1: Write failing tests** in `test_overlay.py`:
  - `test_menu_message_valid`: `message("menu", seconds=6, items=[{"id":"leave","text":"Leave"}])["items"] == [{"id":"leave","text":"Leave"}]`.
  - `test_menu_message_rejects`: `ValueError` for no items, 5 items, id `"stop"`, empty text, 41-char text, seconds 0.
  - `test_menu_boxes_inside_block`: at 1920x1080 with two items, two boxes, each inside `pill.tab_box()` scaled by `h / pill.ART_HEIGHT`, left of each box ≥ `pill.TEXT_X * scale`, not overlapping, `leave` first.
  - `test_menu_boxes_scale`: boxes at 3840x2160 are the 1920x1080 boxes times 2 (±1 px).
  - `test_frame_v2_roundtrip`: `decode_frame(encode_frame(..., items=[("leave",10,20,30,40)]))["items"] == [("leave",10,20,30,40)]` and the data starts with `b"CDNOTE02"`.
  - `test_frame_bytes_menu_has_items`: `frame_bytes` of a settled menu notice decodes with the same ids as `menu_boxes`; of a toast, with `items == []`.
  - `test_menu_clear`: `apply(menu_notice, parse(encode({"op":"clear"})), now)` shows nothing.

- [ ] **Step 2: Run** `cd stack && TMPDIR=/home/paseo/.tmp timeout 600 uv run --no-project --with pytest --with pycairo python -m pytest -q tests/test_overlay.py`. Expected: the new tests FAIL.

- [ ] **Step 3: Implement.** `message` validates `items` for op `menu` (constants `MENU_IDS = ("leave", "close")`, `MAX_MENU_ITEMS = 4`, text ≤ 40). `Notice` gets slot `items`. `draw_pill` gets a `menu` branch calling new `draw_menu(cr, notice, scale, dx)`: `fill_pill` on the block, ring glyph at `BADGE_CX/BADGE_CY` like `draw_pick`, then one chip per item across the block from `TEXT_X` to the block's right inset, equal widths with a gap, chip = rounded box in `pill.track_color` darker/lighter than the pill (builder picks from `pill.py`), word fitted with `fit_words` in white. `menu_boxes` is the same geometry with `dx = 0`, pure arithmetic (no cairo), and `draw_menu` must use it so drawing and hit areas cannot drift. Pointer note: boxes are where the chip sits once settled; during the slide-in they lag by at most `SLIDE`, accepted. Frame trailer struct: `FRAME_ITEM = struct.Struct("<16siiII")`, count `struct.Struct("<I")`. `CDNOTE01` stays readable by `decode_frame`.

- [ ] **Step 4: Run** the Step 2 command. Expected: all pass.

- [ ] **Step 5: Commit** `overlay: menu pill state with item boxes in the notice frame (v2)`. Stage only `overlay.py`'s content change and the test; keep its file mode as in HEAD (`git diff` must show no mode change for overlay.py).

### Task 2: Server reads frame v2

**Files:**
- Modify: `stack/server/src/notice_frame.hpp`, `stack/server/src/notice_frame.cpp`
- Test: `stack/server/tests/test_notice_frame.cpp`

**Interfaces:**
- Produces: `struct NoticeItem { std::string id; int x, y, width, height; };` `NoticeFrame::items` (`std::vector<NoticeItem>`); `std::vector<NoticeItem> NoticeReader::items_for(int width, int height) const` (empty when no frame), boxes in the stream frame's pixels scaled exactly like `scaled_for` scales the image.

- [ ] **Step 1: Write failing tests**: `v2_items_parse` (two items, ids and boxes exact), `v1_still_parses` (items empty), `v2_truncated_trailer_rejected` (count 2, one item present: no frame), `v2_count_over_four_rejected`, `items_scale_with_frame` (root 1920x1080, item `(100,50,300,80)`, `items_for(1280,720)` gives `(67,33,200,53)` ±1), `no_file_no_items`.

- [ ] **Step 2: Run** `~/.tmp/couchdogs/m6/cxx-test.sh /workspace/mine/couchdogs -R notice`. Expected: FAIL (compile error on `items`).

- [ ] **Step 3: Implement.** `kNoticeMagicV2 = "CDNOTE02"`, `kNoticeMaxItems = 4`, `kNoticeItemSize = 32`. The id is the bytes up to the first zero, ASCII letters only, else the frame is rejected. Scaling rounds like the image's position does in `scaled_for`.

- [ ] **Step 4: Run** the Step 2 command, then the whole suite (`cxx-test.sh` with no filter). Expected: all pass.

- [ ] **Step 5: Commit** `server: notice frame v2 carries the menu's item boxes`.

### Task 3: Runner menu endpoint

**Files:**
- Modify: `stack/runner/screens.py`, `stack/runner/api.py` (route + module docstring), `stack/images/screen/overlay.py` only if Task 1 left the runner's `_notice` mirror out of step (it should not)
- Test: `stack/tests/test_runner_screens.py`

**Interfaces:**
- Consumes: the menu op from Task 1.
- Produces: `Screens.menu(device: str, item: str | None = None) -> dict`; `POST /screens/<device>/menu`. `MENU_SECONDS = 6`.

- [ ] **Step 1: Write failing tests** (with the existing fakes in that file):
  - `test_menu_open_leave_only`: device joined to a screen showing its shell: the device gets a notify `{"op":"menu","items":[{"id":"leave","text":"Leave"}],"seconds":6}`.
  - `test_menu_open_with_close`: joined screen front app YouTube: items `leave`, then `close` with text `Close YouTube`.
  - `test_menu_not_joined`: `ScreenError`, nothing notified.
  - `test_menu_leave`: `menu(d, "leave")` after an open: a `clear` to the device, then the same effects as `go_home(d)` (join ended, "Left <screen>" toast).
  - `test_menu_close`: stops the noted app on the joined screen, `clear` to the device, device stays joined.
  - `close_after_app_changed`: the joined screen's front changed after open: the noted app is stopped only if still running; a different front app is never stopped.
  - `test_menu_item_without_open`: `ScreenError`.
  - `test_menu_dismiss`: `clear` sent, note dropped.
  - `test_notice_menu_validation`: `_notice` passes a good menu, drops bad ids, >4 items, empty text.
  - API: `POST /screens/<d>/menu` with `{"item": 3}` answers 400.

- [ ] **Step 2: Run** `cd stack && TMPDIR=/home/paseo/.tmp timeout 900 uv run --no-project --with pytest --with pyyaml python -m pytest -q tests/test_runner_screens.py tests/test_runner_api.py`. Expected: new tests FAIL.

- [ ] **Step 3: Implement.** `_notice` learns `menu` with the same rules as `overlay.message`. `Screens.menu`: open reads `self._joins`, the joined screen's runner `front()`/`front_title()` (skip `VIEWER_APP`), stores `self._menus[device] = {"screen", "app_id"}` under `self._lock`, notifies. `leave` = notify clear + `go_home(device)`; `close` = notify clear + `_screen_runner(screen).stop(app_id)` when `app_id in runner.running()`; `dismiss` = notify clear. An item pops the note. A leave or join also drops the note. Title in `Close <title>` cut so the text stays ≤ 40.

- [ ] **Step 4: Run** the Step 2 command, then the full suite (`cd stack && TMPDIR=/home/paseo/.tmp timeout 900 uv run --no-project --with pytest --with pyyaml python -m pytest -q tests`). Expected: all pass.

- [ ] **Step 5: Commit** `runner: join ring menu (Leave, Close <App>)`. `api.py` is one of the mode-only files: stage the content change, keep HEAD's mode.

### Task 4: Server taps on the ring and the menu

**Files:**
- Modify: `stack/server/src/stream.hpp`, `stream.cpp`, `control.cpp`, `runner_client.hpp`, `runner_client.cpp`, `session_manager.hpp`, `session_manager.cpp`
- Test: `stack/server/tests/test_stream.cpp`, `test_control.cpp`, `fake_stream.hpp` and the fake runner client as needed

**Interfaces:**
- Consumes: `NoticeReader::items_for` (Task 2); runner endpoint (Task 3).
- Produces:
  - `struct Tap { enum class Kind { pass, open_menu, item, dismiss } kind = Kind::pass; std::string item; };`
  - `Tap Stream::tap_at(double fx, double fy);` press position as fractions of the frame. Order: items shown and inside one → `item`; items shown and outside → `dismiss` (the press still reaches the app); else joined and the current marker state is not `none` and inside the ring's drawn box (`Marker::art_for(state, height)` at (0,0)) → `open_menu`; else `pass`. Reads the reader's items under `marker_mutex_`.
  - `virtual void menu(const std::string &device, const std::string &item) {}` on `RunnerClient` (empty `item` = open), `HttpRunnerClient` posts `/screens/<device>/menu` with `{}` or `{"item": ...}`.
  - `void SessionManager::menu(const std::string &device, std::string item);` returns at once, the runner call runs off the caller's thread (builder picks a short-lived thread or the existing worker; it must not wait behind a 30 s launch).

- [ ] **Step 1: Write failing tests:**
  - test_stream: `ring_tap_opens_menu` (joined, badge state, tap at (0.01,0.01) → `open_menu`), `own_screen_tap_passes` (not joined, same spot → `pass`), `item_tap` (frame v2 file with `close` box → `item`, `"close"`), `outside_tap_dismisses`, `expired_menu_passes` (file removed → `pass`).
  - test_control: left button press on the ring sends no `button` datagram to the input daemon and calls the fake runner's `menu(device, "")`; its release sends nothing (`eaten_release_stays_eaten`, also when the stream's state changed between press and release); a touch `down` on an item eats that finger's `move` and `up` and calls `menu(device, "close")`; a `dismiss` press is sent to the app and calls `menu(device, "dismiss")`; a right click on the ring passes.

- [ ] **Step 2: Run** `~/.tmp/couchdogs/m6/cxx-test.sh /workspace/mine/couchdogs -R "stream|control"`. Expected: FAIL.

- [ ] **Step 3: Implement.** In `control.cpp`, the left button press uses the stream's pointer fractions, a touch `down` its own x/y; only a press asks `tap_at`. Per control session: `bool left_eaten` and a set of eaten touch ids; the matching release/moves/cancel are dropped and the flag cleared. `pointer_used` / `pointer_touched` still run for eaten input so the drawn pointer behaves the same.

- [ ] **Step 4: Run** the full local suite (`cxx-test.sh` with no filter). Expected: all pass.

- [ ] **Step 5: Commit** `server: a tap on the join ring opens its menu, a tap on an item does it`.

### Task 5: Docs

**Files:**
- Modify: `docs/decisions/0033-one-status-pill.md` (amendment: the menu state, items, timeout, who builds it), `docs/decisions/0036-notices-stay-on-their-own-screen.md` (frame v2 trailer), any doc that lists overlay ops or the frame format (`grep -rn CDNOTE01 docs stack`), `local/tv-checks.md` (device check: laptop click on the ring, handheld tap; Leave, Close, tap outside, wait 6 s).

- [ ] **Step 1:** Write the amendments (short, no em dashes).
- [ ] **Step 2:** `git grep -n 'CDNOTE01'` shows no doc that still calls v1 the only format.
- [ ] **Step 3: Commit** `docs: join ring menu (ADR 0033 amendment, ADR 0036 frame v2)` (`local/` is gitignored, edit it but it is not committed).

### Rollout (after the final review)

Build and switch server, runner and screen images with a rollout script in the usual shape (DRY=1 default, `.status/.build-1/0/.switch-1/0` variants, work folder under `/root/.cache/couchdogs/work/menu/`, no rollback tags). Server ctest stage runs in the build. Switch refuses while a device streams; recreates server, runner, web, screen-tv, then the TV shell; device screens take the new overlay at their next start. Then ask the owner to try it on the laptop and the handheld.
