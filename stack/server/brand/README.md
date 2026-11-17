# The art the server bakes into its binary

Three PNGs, baked in at configure time (`make_includable` in
`stack/server/CMakeLists.txt`), so the runtime image needs no asset files.

## The app icon Moonlight lists

`couchdogs-boxart.png` (600x800) is the picture Moonlight shows for the one app.
Moonlight stretches every app picture to 3:4 and shows the name only under its
own placeholder, so it is the dogs with the word under them (a square icon came
out squashed). It is generated from `brand/couchdogs-boxart.svg` (written by
`brand/generate.py`) and kept here because the server image is built from
`stack/server` alone.

    uv run --no-project --with cairosvg python -c \
      'import cairosvg; cairosvg.svg2png(url="brand/couchdogs-boxart.svg", write_to="stack/server/brand/couchdogs-boxart.png", output_width=600, output_height=800)'

## The "On the TV" marker

`on-tv-pill.png` (288x72) and `on-tv-glyph.png` (72x72) are what a device that
joined the TV sees in its own stream: the pill with the TV glyph and "On the TV"
for five seconds after its stream switched to the TV, then the glyph alone
(`src/marker.{hpp,cpp}`, credited in [README](../../../README.md#credits) for the
Quicksand Bold its words are set in). Both are drawn for a 1080p frame and the
server scales them to the frame's height, so the marker keeps its share of the
picture: the margin is 12 px and the pill 72 px tall at 1080p, two thirds of that
at 720p.

    uv run --no-project --with pillow python stack/server/brand/make_marker.py

It supersamples 4x and downscales, so the border and the text stay smooth. Edit
the sizes at the top of that script, not the PNGs.
