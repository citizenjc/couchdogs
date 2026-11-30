# 0048: A touch menu badge for touch-only devices

Status: Accepted (owner, 2026-11-29). Proposed (my call, 2026-11-29, from the
owner's "on a phone streaming its own screen there is no way to leave an app")

## Context

A pad has Guide, a keyboard a lone Escape, and a joined device the ring it taps
to leave. A phone streaming its own screen with no pad has none: backing out of
Moonlight only disconnects, and the app keeps running. The owner asked for the
join ring's strategy exactly, for these devices.

## Decision

The server draws a badge into a device's own stream when Moonlight reported no
pad, the device is joined to nothing, and an app (not its home) is in front. It
is the join badge's 48 px circle in the same place, with a new menu glyph (three
orange bars) instead of the ring: the ring means "joined" and the dog is the
brand. Its words "Menu" crossfade into it in the join fade's 320 ms, then it
dims after DIM_AFTER_MS like the ring. A pad arriving hides it and a pad leaving
brings it back; its home takes taps so shows nothing. A tap opens the overlay's
menu, Home (go_home, so the app keeps running) and Close <app>; outside taps
dismiss it, and opening or item taps are eaten as the join menu's are.

## Consequences

- A baked `menu-pill.png` and `menu-badge.png` join the server's art from the
  same `pill.py`; the overlay draws the same glyph.
- The runner's source answer carries the front app id and the control channel
  tells the stream its pads: both are already polled or seen, so no new traffic.
- Joined devices keep the ring and its menu unchanged.

Amended by ADR 0049: the menu is now Back, Home, Close, and a joined device's menu gains Back too.
