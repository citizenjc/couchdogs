# Join ring menu (short design)

Status: draft for the owner's approval, 2026-11-24.

## Intent

A device joined to another screen shows the join ring at the top left of its
picture. Today it can leave only by holding Back (pad) or Esc (keyboard). The
owner wants the ring to be tappable and clickable, since touch and mouse
already reach the server (ADR 0028), with a menu that leaves the join.

## Goals

- Tap or click on the ring opens a menu in the logo block: **Leave**, and
  **Close <App>** when the joined screen has an app in front. A joiner may
  close it (owner, 2026-11-24).
- Tap or click on an item does it. Tap or click anywhere else closes the menu
  and still reaches the app. The menu closes on its own after a few seconds
  without input.
- The menu looks like the notice pill (owner: "same way we did
  notifications"): drawn by the device screen's own overlay daemon, blended
  into that device's own stream (ADR 0036), the same block, font, radius and
  track as toasts, Volume and the letter picker.

## Non-goals

- No pad or TV path: Back held stays the way to leave there.
- No other items (settings, volume) for now.

## Anti-goals

- A second pill renderer in the server (the owner ruled out reinventing it).
- A menu bigger than the logo block (ADR 0033, "exactly the block").
- A tap meant for the app that gets swallowed when no menu is up.

## Approaches

- **A (picked):** the overlay draws the menu as a new pill state; the server
  routes taps. Same code as every other notice.
- B: the server draws it from baked art like the ring. Needs text drawing or
  per-app art in C++: a second renderer. Rejected.

## How (decided, my calls unless marked)

1. **Open.** When the device is joined (marker state is badge or the words) and
   a touch-down or left click lands inside the ring's drawn box, the server
   eats that tap (and its release) and asks the runner for the menu
   (`POST /screens/<device>/menu`). The runner knows the joined screen and its
   front app and sends the device's overlay a `menu` message.
2. **Draw.** New overlay op `{"op": "menu", "items": [{"id": "leave", "text":
   "Leave"}, {"id": "close", "text": "Close YouTube"}], "seconds": 6}`: the
   block split into chips the way `pick` draws its letters, words fitted with
   `pill.fit`. A menu covers the ring while it shows, like any notice.
3. **Hit areas.** The notice frame file carries the item boxes so the server can
   hit-test without knowing the layout: header version `CDNOTE02`, after the
   pixels a count and `{id, x, y, w, h}` per item (root coordinates, scaled
   with the pill like the pixels). `CDNOTE01` files still read, with no items.
4. **Act.** While a frame with items is up, a tap inside an item box is eaten
   and sent to the runner: `leave` = `POST /screens/<device>/home` (the same
   path Back held uses, so the "Left <screen>" toast and the Leave card follow
   as today); `close` = stop the joined screen's front app (as Close it on the
   Leave card does). The overlay gets `clear`. A tap outside the box clears the
   menu and goes to the app as usual.
5. **Docs.** ADR 0033 amendment (the menu state), ADR 0036 note (frame v2),
   `local/tv-checks.md` entry for the device check.

## Left to the builder

Exact chip widths and the menu timeout, the server's eat-the-release
bookkeeping, and test names. Server ctest, overlay pytest and runner pytest
cover the new paths; the real check is on a device (laptop click, handheld
tap).
