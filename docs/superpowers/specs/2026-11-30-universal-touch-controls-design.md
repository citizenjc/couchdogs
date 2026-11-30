# Universal touch controls: design

Status: approved by the owner, 2026-11-30.

## Intent

On a phone or tablet streaming a Couchdogs screen, the owner wants "universal controls that always work for touch screens", and what is missing is "the scrolling and navigation basically". Today every app has to solve touch on its own, and most do not: RTP Play grew its own drag-to-scroll code, and lists in YouTube Music or Plex do not move under a finger.

Root cause (found while looking at RTP Play): the input daemon (`stack/images/screen/input.py`, ADR 0028) turns a one-finger move into a held left button, a mouse drag. Chromium and most desktop toolkits do not scroll on a mouse drag, so a swipe selects text or does nothing. Two fingers scroll, but nobody tries two fingers on a TV app. And there is no Back on a touch-only device: the remote's Back key has no touch equivalent.

## Goals

- In watch apps a one-finger swipe scrolls, and keeps gliding briefly after the finger lifts, like a phone.
- A tap is still a click, exactly where the finger landed.
- Sliders (a player's seek bar, a volume bar) still work: hold the finger still briefly, then drag.
- A Back that works in every app, from the touch menus.
- One place in Couchdogs, so every app gets it, including apps we do not write.

## Non-goals

- Pinch zoom, long-press as right click, edge swipes.
- Changing touch in games: Steam and ES-DE keep today's one-finger drag.
- On-screen keyboard (separate topic).

## Approaches

1. **Couchdogs-level, per app kind (chosen by the owner).** The input daemon learns a touch mode for the app in front: `scroll` or `drag`. Each recipe gets a `touch:` setting that defaults from its `kind`. Back goes in the touch menus.
2. Per app: each app adds its own drag-to-scroll (what RTP Play did). Only works for apps we write; YouTube, Plex, Spotify stay broken.
3. Real touch events: give apps a virtual touchscreen so Chromium does its own touch scrolling. Best feel, but Gamescope's Xwayland and our XTest path have no touch device, so it is a much larger change with unknown support per app.

## Design

**Recipe field.** `touch: scroll | drag`, top level in a recipe. When missing: `scroll` if `store.kind` is `watch`, `drag` otherwise (including recipes with no `store` block). The recipe loader validates it like other choices.

**How the daemon learns it.** The runner already tells padd about every front change (`padd.front(...)` in `runner.py`). On the same change it sends a datagram to that screen's `input.sock`: `{"op":"touch-mode","mode":"scroll"}`. The shell in front counts as `scroll`. The daemon keeps one mode per screen and applies it to the next gesture (never mid-gesture). A daemon that restarts starts in `drag` until the runner's next message, so the runner also re-sends on its own start.

**Scroll mode, one finger.**
- Finger lands: the pointer moves there, nothing pressed (as today).
- Finger lifts without moving past SLOP: a click at the landing point (as today).
- Finger moves past SLOP: a scroll. Movement turns into wheel notches, natural direction, through the same `scroll_units` path two-finger scrolling uses.
- Finger lifts while moving: glide. The daemon keeps sending notches at the release speed, slowing down, and stops after a short time or as soon as any finger lands.
- Finger held still for a short hold before it moves: a drag with the button held, as in drag mode today. This is how sliders work.

**Drag mode.** Exactly today's behaviour.

**Two fingers.** Unchanged in both modes: a scroll.

**Back.** A new menu item `{"id":"back","text":"Back"}`:
- In the badge menu on a touch-only device's own screen, first: Back, Home, Close.
- In the join ring menu when a phone is joined to another screen: Back, Leave, Close.

Choosing it sends one Escape press and release to the front app through that screen's `input.sock` (a remote's Back is Escape, `peripherals.py`). It must be a single tap: a lone Escape held 1 s is Home. The menu stays closed after Back, so tapping Back again means opening the menu again.

**RTP Play.** Its own drag-scroll code is removed once this ships (the 0.5.1 release with search, A-Z and the back chip fix goes out first, separately).

**Docs.** ADR 0049 records the touch mode and the Back item, amending ADR 0028 (touch) and ADR 0048 (badge menu). `docs/using.md` gets the new gestures. The recipe format doc gets `touch:`.

## Calls made after the builder check (mine, the owner can overrule)

- **Back's path.** The runner already handles menu choices (`screens.py`, beside leave, close and home), so it handles `back` too and sends the Escape tap to the screen's `input.sock`, the same way the LAN page's Type box sends keys there.
- **Back in the shell.** Shown there too: it does what a remote's Back does in the shell, so every screen has the same menu.
- **Timers.** The hold and the glide run off the daemon's own worker loop (`tick()`), waiting a short step instead of `WORKER_TICK_S` while one is pending. No extra thread: XTest stays on one connection.
- **The hold fires on time.** After the hold the button goes down at the landing point, without waiting for a move, so a slider grabs where the finger is. A hold that ends in a lift with no move is still a click.
- **Mode changes.** A `touch-mode` message that changes the mode stops any glide (the runner repeats the mode on every reconcile pass, so an unchanged mode must not), and is never dropped when the queue is full (added to the non-droppable set). The mode is per screen, shared by every device on it. An app with no recipe gets `drag`.

## Left to the builder

- The hold time before a drag starts, the glide decay and its stop time: tune on the TV, start near 400 ms hold and a glide under 1 s.
- Notch size per pixel of finger movement, so a swipe moves the page about as far as the finger moved.
- Whether the badge menu needs `MAX_MENU_ITEMS` raised (three items fit today's four).

## Anti-goals

- A tap that sometimes scrolls or a scroll that sometimes clicks. Click versus scroll is decided only by the SLOP distance, as today.
- Anything in games changing.
