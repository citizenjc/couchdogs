# Controller indicator (short design)

Status: approved by the owner 2026-11-24 ("Either way, looks good"), top right.

## Intent

The owner wants to see at a glance how many controllers a screen has, with
batteries "like some consoles do", and to stop using the plain "No controller"
box above the bottom bar (owner: "why another brand new plain box ... instead
of a modal or some other element we already defined?").

## Goals

- Top right of the header, left of the clock: one glyph per input playing on
  that screen now (pad, remote, keyboard, mouse), pads with their player number.
- Battery as 4 bars where the input reports one; amber at one bar; a charging
  pad shows a bolt. No battery known: the glyph alone. No toast.
- Each screen shows its own: the inputs that play on it now. A device that
  joined the TV adds its pad to the TV's row as the player it plays as.
- Replaces the `#controller` box: with nothing on the TV, a dim pad glyph and
  "Pair a controller"; while auto-pair works, "Pairing <name>…"; then the glyph.
  The wizard's controller page stays.

## Non-goals

- Device keyboards and mice (the laptop's own keys): not shown, they are the
  device itself. Host keyboards, mice-with-keys and remotes on the TV are.
- No battery warnings beyond the amber bar, no per-pad names.

## Approach (my call)

padd already knows every pad and the screen it plays on (router `_Real`:
`screen`, `player`) and the host's keyboards and remotes. It replaces the
`POST /local` counts with `POST /inputs`:
`{"pads": n, "keys": n, "screens": {screen: [{"kind", "player", "battery", "charging"}]}}`
(`pads`/`keys` keep the old meaning for the no-controller logic). Sent on
change at once, and every 30 s as now. The runner keeps it and adds `inputs`
to every screen's home; the shell draws it. The TV's `controller` field
(auto-pair state) stays and now feeds the dim glyph and its words.

Battery:
- Host pads: the kernel's `power_supply` under the pad's HID device
  (`capacity`, `status`), read on each pass. Not every pad exposes it.
- Device pads: Moonlight sends `CONTROLLER_BATTERY` (our RTSP already offers
  controller extras, featureFlags 3). The server forwards it to padd as op
  `battery` (device, pad, percent or null, charging) instead of dropping it.

Rejected: drawing the indicator in the server's stream (the shell already
owns the header). BlueZ `Battery1` was rejected here at first, then added as
a second source (2026-11-24, `2026-11-24-home-polish-design.md`): padd passes
the pad's HID `uniq` address, which links a BlueZ device to the input.

## Also in this change

Auto-pair logs why it skips a near, named, unpaired input, once per reason
change (owner: "it eventually paired, took ages"), to find the delay. Reasons
include "no name yet".

Built 2026-11-24 (ADR 0038 amendment): the header indicator replaced the
`#controller` panel.

## Left to the builder

Glyph drawings (simple inline SVG), exact kind test for keyboard vs remote
(letter keys = keyboard; otherwise remote).
