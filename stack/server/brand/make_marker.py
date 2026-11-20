"""The join ring's PNGs: the server's baked art and the viewer's ring.

The look lives in one module, `stack/images/screen/pill.py` (ADR 0033): the
geometry, colours, glyphs and fonts of the one pill every notice uses. This
script is its command line, and writes:

  * into this folder, run with no arguments (the server bakes these):
      join-badge.png        the ring, while joined
      leave-00.png ... leave-29.png   a hold filling up: the ring growing into
                                      "Leave" with its meter
      pointer.png           the mouse pointer a device's stream draws
                            (Gamescope's PipeWire capture has none, ADR 0028)
  * for the viewer (stack/images/viewer/view.sh runs it at start):
      make_marker.py --height 720 --out DIR
    writes glyph.png, the ring, for a screen `--height` tall.

No words: the joined screen's own toast says who joined (runner `join()`), so
a second pill with words said the same thing twice (owner, 2026-11-20).

The art is drawn for a 1080p screen and every drawer scales it to its own
height, so the pill keeps its share of the picture: the margin is 12 px and
the ring 72 px tall at 1080p, two thirds of that at 720p. It supersamples 4x
and downscales, so the border stays smooth.

    uv run --no-project --with pillow python stack/server/brand/make_marker.py

Edit the numbers in pill.py, not the PNGs.
"""
import argparse
import os
import sys

# Importing the art module must not leave __pycache__ in the image source tree:
# stack/tests/test_images reads every file under stack/images as text.
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
# The one art module lives beside the screen overlay, because the screen image
# is built from stack/images/screen alone (compose.build.yml) and its daemon
# draws the same pill. The viewer image copies it beside this script.
for candidate in (HERE, os.path.join(HERE, "..", "..", "images", "screen")):
    if os.path.isfile(os.path.join(candidate, "pill.py")):
        sys.path.insert(0, candidate)
        break
import pill  # noqa: E402


# The pointer, in 1080p pixels: the classic arrow, tip at (0, 0), which is its
# hotspot (marker.hpp draws it with the tip on the pointer's position). About
# the size of X's default cursor at 1080p. Not a pill, so it lives here, not in
# pill.py: only the server draws it.
POINTER_H = 28
POINTER_OUTLINE = 2
POINTER_FILL = (250, 247, 242, 255)   # pill.WHITE, the home screen's warm white
POINTER_EDGE = (18, 19, 24, 255)      # pill.BG without its transparency
POINTER_SHAPE = [(0, 0), (0, 21), (5, 16.5), (8.5, 24.5), (11.5, 23.2), (8.2, 15.4), (15, 15.4)]


def render_pointer():
    """The pointer, outline included, supersampled like the pill."""
    from PIL import Image, ImageDraw
    ss = pill.SS
    unit = POINTER_H / 25.0
    pad = POINTER_OUTLINE
    width = int(16 * unit) + 2 * pad + 1
    height = POINTER_H + 2 * pad + 1
    image = Image.new("RGBA", (width * ss, height * ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    points = [((pad + x * unit) * ss, (pad + y * unit) * ss) for x, y in POINTER_SHAPE]
    # The outline is the shape drawn fat underneath, then the fill on top: a
    # pointer on a white page and on a dark one both keep their edge.
    draw.polygon(points, fill=POINTER_EDGE)
    draw.line(points + [points[0]], fill=POINTER_EDGE, width=2 * POINTER_OUTLINE * ss, joint="curve")
    draw.polygon(points, fill=POINTER_FILL)
    return image.resize((width, height), Image.LANCZOS)


def server_art(out):
    """The server's baked PNGs, at the server's 1080p frame height."""
    made = []
    badge = pill.render_badge()
    badge.save(os.path.join(out, "join-badge.png"))
    made.append(("join-badge.png", badge.size))
    frames = pill.render_progress_frames()
    for i, image in enumerate(frames):
        name = f"leave-{i:02d}.png"
        image.save(os.path.join(out, name))
    made.append((f"leave-00.png..leave-{len(frames) - 1:02d}.png", frames[-1].size))
    pointer = render_pointer()
    pointer.save(os.path.join(out, "pointer.png"))
    made.append(("pointer.png", pointer.size))
    for name, size in made:
        print(f"{name} {size[0]}x{size[1]} (1080p screen height)")


def viewer(argv):
    """--height H --out DIR: the ring for a screen H tall, as glyph.png in DIR."""
    p = argparse.ArgumentParser(prog="make_marker.py")
    p.add_argument("--height", type=int, default=pill.ART_HEIGHT)
    p.add_argument("--out", required=True)
    a = p.parse_args(argv)
    ring = pill.at_height(pill.render_badge(), a.height)
    ring.save(os.path.join(a.out, "glyph.png"))
    print(f"glyph.png {ring.size[0]}x{ring.size[1]}")


def main():
    if len(sys.argv) > 1 and sys.argv[1].startswith("--"):
        viewer(sys.argv[1:])
        return
    server_art(sys.argv[1] if len(sys.argv) > 1 else HERE)


if __name__ == "__main__":
    main()
