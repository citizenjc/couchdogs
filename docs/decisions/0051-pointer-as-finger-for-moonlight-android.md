# 0051: An absolute pointer stands in for one finger in scroll mode

Status: Accepted.

## Context

Moonlight Android has native touch passthrough disabled ("Disable native touch
passthrough for now", `trySendTouchEvent` in `Game.java`), so the owner's phone
with trackpad mode off never sends `touch` ops. A recorded one-finger swipe
arrives as `abs`, then button 1 down, about 25 `abs` moves every 8 ms, then
button 1 up; a tap is `abs`, button down, button up about 100 ms later. The
scroll-mode gesture code in `couchdogs-input` (ADR 0049) never ran for it, so a
swipe dragged instead of scrolling.

## Decision

In scroll mode, a device's left-button press made with an absolute pointer is
one finger: button 1 down at the device's last `abs` position is a finger down,
`abs` while held is a finger move, and button 1 up is a finger up. It reuses the
existing one-finger gesture (slop, tap click, scroll, glide, hold-then-drag, a
new press stopping a glide), so the press does not reach X until the gesture
decides. A device whose most recent pointer op was `rel` keeps plain buttons, as
does every device in drag mode. Buttons 2 to 5, keys and scroll ops are
unchanged, and a `release` or device leave ends a pending pointer-finger.

## Consequences

A watch app scrolls from Moonlight Android without any touch packets. An
absolute mouse also swipes to scroll in a watch app, for example Moonlight PC
without mouse capture; a real mouse drag there needs trackpad (relative) mode.
Amends ADR 0049.

Amended by ADR 0052: on a device paired as a Handheld, Phone or Tablet, that
finger also draws no pointer.
