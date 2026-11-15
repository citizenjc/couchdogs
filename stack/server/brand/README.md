# The app icon Moonlight lists

`couchdogs-icon.png` is the home screen's mark in a form Moonlight's app list can
show (256x256 PNG). It is generated from `stack/brand/couchdogs-icon.svg` and
kept here because the server image is built from `stack/server` alone; the
server bakes the PNG into its binary at configure time, so the runtime image
needs no asset file.

    uv run --no-project --with cairosvg python -c \
      'import cairosvg; cairosvg.svg2png(url="brand/couchdogs-icon.svg", write_to="stack/server/brand/couchdogs-icon.png", output_width=256, output_height=256)'
