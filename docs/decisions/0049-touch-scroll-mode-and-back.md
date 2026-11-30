# 0049: Touch scroll mode and Back in the touch menus

Status: Accepted (owner, 2026-11-30).

## Context

The input daemon (ADR 0028) turns a one-finger move into a held left button, a
mouse drag, so Chromium and most desktop toolkits do not scroll on a swipe. Two
fingers scroll, but nobody tries two fingers on a TV app. And a touch-only
device has no Back: the remote's Back key has no touch equivalent. The owner
wanted scrolling and navigation that work in every app, not one app at a time.

## Decision

Recipes gain `touch: scroll | drag`, defaulting to `scroll` when `store.kind`
is `watch` and `drag` otherwise (also with no `store` block). The runner sends
the front app's mode to that screen's `couchdogs-input` socket on every front
change (`{"op":"touch-mode","mode":...}`); the shell in front is `scroll`, a
front with no recipe (the viewer included) is `drag`, and a restarted daemon
starts in `drag` until the next message. In scroll mode a one-finger move past
SLOP scrolls through the two-finger path, a fast lift glides on and slows, a
still hold before moving starts a drag so sliders work, and a tap is still a
click. Drag mode and two-finger scroll are unchanged. The touch menus gain a
Back item, always first: Back, Home, Close on a device's own screen, and Back,
Leave and (when an app is in front) Close on a joined one. Back sends one
Escape tap (the remote's Back key) to the input socket of the screen the menu
was opened for.

## Consequences

Every watch app scrolls without its own code, so RTP Play's drag code can go.
A mode applies from the next finger down, never mid-gesture, and a mode change
stops any glide. Back is a single tap because a lone Escape held 1 s is Home.
The badge menu keeps its rule (no pad, not joined; ADR 0048). Amends ADR 0028
and ADR 0048.

Amended by ADR 0051: in scroll mode an absolute pointer's left button stands in
for one finger, because Moonlight Android sends swipes as `abs` with button 1.
