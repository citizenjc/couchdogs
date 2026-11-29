# The art the server bakes into its binary

The PNGs here are baked in at configure time (`make_includable` in
`stack/server/CMakeLists.txt`), so the runtime image needs no asset files. The
look itself is one module, `stack/images/screen/pill.py` (ADR 0033), which the
screen overlay, the viewer and this script all use: edit its numbers, not the
PNGs.

## The app icon Moonlight lists

`couchdogs-boxart.png` (600x800) is the picture Moonlight shows for the one app.
Moonlight stretches every app picture to 3:4 and shows the name only under its
own placeholder, so it is the dogs with the word under them (a square icon came
out squashed). It is generated from `brand/couchdogs-boxart.svg` (written by
`brand/generate.py`) and kept here because the server image is built from
`stack/server` alone.

    uv run --no-project --with cairosvg python -c \
      'import cairosvg; cairosvg.svg2png(url="brand/couchdogs-boxart.svg", write_to="stack/server/brand/couchdogs-boxart.png", output_width=600, output_height=800)'

## The status pill

What the server blends into one guest's stream (ADR 0033):

- `on-tv-pill.png` (735x108): "On the TV" with the screen glyph, for three
  seconds after the stream switched to the TV.
- `on-screen-pill.png`: the same pill with "On another screen", for a device
  that joined another device's screen.
- `join-badge.png` (82x89): the join ring alone, while a device keeps watching
  another screen: a 48 px ring that fades down to about 40% opacity ten seconds
  after it appears and stays there (a hold shows it at full opacity).
- `menu-pill.png`: "Menu" with the three-bar glyph, and `menu-badge.png`: the
  same bars alone, for a touch-only device on its own screen with an app in
  front (ADR 0048). They fade and dim like the join art.
- `leave-00.png` ... `leave-29.png`: a hold's progress, one frame per step from
  the ring to "Leave" with its meter full. The stream picks the frame that
  matches the hold's elapsed time, so the animation is the drawer's own.
- `pointer.png` (22x33): the mouse pointer, tip at (2, 2). Not a pill:
  Gamescope's PipeWire capture has no cursor, so the server draws this one into
  a device's stream while its mouse moves (ADR 0028). Its shape and colours are
  in `make_marker.py`.

All are drawn for a 1080p frame and the server scales them to the frame's
height. Each is drawn from the frame's top left corner, so it lands in the
shell's logo block (ADR 0033, amended 2026-11-21): the badge a 48 px circle left
of the dog mark, a words pill the block's own 86 px tall shape, two thirds of
that at 720p. The Quicksand Bold the words are set in is credited in
[README](../../../README.md#credits).

    uv run --no-project --with pillow python stack/server/brand/make_marker.py

It supersamples 4x and downscales, so the border and the text stay smooth. A
test (`stack/tests/test_pill_art.py`) checks the few numbers the server repeats
in `src/marker.hpp`, and that frame 0 is exactly the badge.
