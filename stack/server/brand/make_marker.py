"""The "On the TV" marker's art: a pill with the TV glyph and its words, and the
glyph alone.

A device that joined the TV sees the TV's picture and needs to know it is not
looking at its own screen; src/marker.hpp has the design and the server draws
these into that device's stream only. The shapes are drawn for a 1080p frame and
the server scales them to the frame's height, so the sizes below are 1080p
pixels. They follow the approved mockup at about three times its preview scale,
so the words read from a couch.

Writes on-tv-pill.png and on-tv-glyph.png next to this file:

    uv run --no-project --with pillow python stack/server/brand/make_marker.py

Every size below is in 1080p pixels. The mockup's 2 px border and 5 px padding
belong to its smaller preview; here the pill is 72 px tall, so the border is 4 px
and the vertical padding 6 px, and the proportions hold.
"""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
# The same Quicksand Bold the home screen uses (SIL OFL 1.1, see its OFL.txt
# beside the font); the words are drawn here rather than set in the shell, so the
# server needs the TTF at build time, not at runtime.
FONT = os.path.join(HERE, "..", "..", "shell", "web", "brand", "Quicksand-Bold.ttf")

# The mockup's palette: the home screen's warm white on the focus orange.
WHITE = (250, 247, 242, 255)      # #FAF7F2
ORANGE = (252, 119, 73, 255)      # #FC7749
BG = (18, 19, 24, 217)            # rgba(18, 19, 24, 0.85)

PILL_H = 72
BORDER = 4
PAD_LEFT = 10
PAD_RIGHT = 20
GAP = 10
GLYPH = 56       # the 64-unit glyph drawn at 56 px
TEXT_PX = 40
SS = 4           # supersample, then downscale: smooth edges and readable text

WORDS = "On the TV"


def draw_glyph(draw, x, y, size):
    """The mockup's glyph, viewBox 0 0 64 64, top left at (x, y): a warm white TV
    body with an orange screen, no stand (the words already say what it is)."""
    f = size / 64.0
    draw.rounded_rectangle([x + 6 * f, y + 10 * f, x + 58 * f, y + 44 * f],
                           radius=4 * f, fill=WHITE)
    draw.rounded_rectangle([x + 11 * f, y + 15 * f, x + 53 * f, y + 39 * f],
                           radius=1.5 * f, fill=ORANGE)


def words_font(word_size):
    """The words' font, their measured width and the offsets that centre them on
    the glyph rather than on the font's ascent and descent, which Quicksand's
    caps and lowercase do not fill evenly."""
    font = ImageFont.truetype(FONT, word_size)
    left, top, right, bottom = font.getbbox(WORDS)
    return font, right - left, left, top, bottom


def make():
    font, words_w, left, top, bottom = words_font(TEXT_PX * SS)
    height = PILL_H * SS
    glyph = GLYPH * SS
    width = (PAD_LEFT + GLYPH + GAP) * SS + words_w + PAD_RIGHT * SS

    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    # The outline is drawn inside the pill's bounds, so the image is exactly the
    # shape and the server can place it at the mockup's 12 px margin.
    draw.rounded_rectangle([0, 0, width - 1, height - 1], radius=height / 2,
                           fill=BG, outline=ORANGE, width=BORDER * SS)
    draw_glyph(draw, PAD_LEFT * SS, (height - glyph) / 2, glyph)
    text_x = (PAD_LEFT + GLYPH + GAP) * SS
    # getbbox returned offsets from the text origin; undo them and centre the
    # visible box on the pill's middle.
    text_y = (height - (top + bottom)) / 2
    draw.text((text_x - left, text_y), WORDS, font=font, fill=WHITE)
    return image.resize((width // SS, height // SS), Image.LANCZOS)


def make_glyph_only():
    side = PILL_H * SS
    glyph = GLYPH * SS
    image = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([0, 0, side - 1, side - 1], radius=side / 2,
                           fill=BG, outline=ORANGE, width=BORDER * SS)
    draw_glyph(draw, (side - glyph) / 2, (side - glyph) / 2, glyph)
    return image.resize((side // SS, side // SS), Image.LANCZOS)


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else HERE
    full = make()
    glyph = make_glyph_only()
    full.save(os.path.join(out, "on-tv-pill.png"))
    glyph.save(os.path.join(out, "on-tv-glyph.png"))
    print(f"on-tv-pill.png {full.size[0]}x{full.size[1]}, "
          f"on-tv-glyph.png {glyph.size[0]}x{glyph.size[1]} (1080p frame height)")


if __name__ == "__main__":
    main()
