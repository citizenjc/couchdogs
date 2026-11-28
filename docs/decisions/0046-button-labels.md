# 0046: Button labels follow the controller family

Status: Accepted (owner approved the proposal, 2026-11-28)

## Context

The shell named every pad button as if it were an Xbox pad (A, B, Guide, X),
but a household may hold a PlayStation pad or a Switch Pro. padd already maps
buttons by position (the bottom face button is OK, the right one Back), so the
actions do not change: only the letters and symbols printed on the pad do.

## Decision

padd gives every pad entry a `family` (`xbox`, `playstation` or `nintendo`).
Host pads take it from their USB/Bluetooth vendor id (Sony 0x054c,
Nintendo 0x057e, anything else Xbox). A streaming device's pad takes it from
Moonlight's `controller_type`, which the server passes to padd in the `arrive`
datagram. The shell draws every pad name from a table per family: A/B,
cross/circle with PS, Create, Options and square, or B/A with Home, minus and
plus. Settings > Controls' Button labels choice (Automatic, Xbox,
PlayStation, Nintendo, a household value like Clock) fixes a pad that reports
the wrong maker.
Automatic is the family of the screen's lowest-numbered pad, or Xbox with none.

On the Switch Pro's SDL entry (`030000007e0500000920000011810000`) the OK
target binds to the pad's lowest joystick button, which the kernel exposes as
BTN_SOUTH, the bottom face button printed B: the OK chip reads B and Back A.

## Consequences

The bottom bar, Settings > Controls, the wizard and the Home-hold notice name the
pad in the person's hands; a remote's OK, Back and Menu stay as they were.
The glyphs are small navy line SVGs drawn as images (Servo has no inline SVG).
Alternatives turned down: Xbox labels only (the owner's complaint), and asking
which pad at setup (the maker already says, and Settings covers the rest).

Note (2026-11-28): Settings now has separate Controls and About rows; "Help &
about" above means that Help section.

Amendment (2026-11-28): Settings > Controls now holds the Button labels choice
as its first item, and the separate Button labels row under Household is gone.
The owner expected to change the scheme in Controls, which showed the family in
use as its value but only opened the legend, so the choice lives where it is
read. The values and the `button_labels` POST are unchanged, and picking one
redraws the legend at once. Controls moves from Help to Household (the slot the
old row had); Help keeps About alone.
