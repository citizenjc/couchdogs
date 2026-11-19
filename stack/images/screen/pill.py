"""The status pill's art: one definition of the look, every drawer uses it (ADR 0033).

A notice on a screen is one pill, top left at the marker's margin, in one of
four states:

    toast     words, a few seconds
    prompt    words and key chips (the shell's pairing card keeps its own art)
    badge     one glyph, the join ring, while joined
    progress  a hold filling up (the ring grows into its words)

The pill is drawn for a 1080p screen and every drawer scales it to its own
height, so it keeps the same share of the picture: the margin is 12 px and the
pill 72 px tall at 1080p, two thirds of that at 720p.

This module is the one art source. It holds the geometry, colours, glyphs and
fonts; `render_*` draws the PNGs the server bakes and the viewer shows (Pillow),
and the screen overlay draws the same shapes with cairo from `glyph_shapes`
(imported there). Pillow is imported only inside the render functions, so the
module imports where Pillow is not installed (the screen image, the tests).

The words are set in the same Quicksand Bold the home screen uses (SIL OFL 1.1,
`stack/shell/web/brand/OFL.txt`). The screen image does not carry the font, so
the overlay uses the system sans at bold weight; the geometry and the words are
this module's either way, and the font file is used wherever one is installed.

Regenerate the server's and the viewer's art with:

    uv run --no-project --with pillow python stack/server/brand/make_marker.py
"""
import os

# --- Geometry, at a 1080p screen height --------------------------------------
ART_HEIGHT = 1080      # the height every size below is drawn for (marker.hpp)
MARGIN = 12            # from the screen's top left corner (marker.hpp)
PILL_H = 72
# A join's pill (the server's in a stream, the viewer's on the TV) sits one row
# lower: the picture it is drawn on is another screen, whose own notices show
# in the first row, and neither must cover the other.
JOIN_TOP = MARGIN + PILL_H + MARGIN
BORDER = 4
PAD_LEFT = 10          # before the glyph
PAD_RIGHT = 20
GAP = 10               # glyph to words
GLYPH = 56             # the 64-unit glyph drawn at 56 px
TEXT_PX = 40           # toast and prompt words
PROGRESS_TEXT_PX = 34  # progress words: the meter shares the pill
PAD_BOTTOM = 12
TRACK_H = 8
TRACK_MIN = 72         # narrowest meter, so a short label still shows a bar
PROGRESS_STEPS = 30    # frames the server bakes and picks from (marker.hpp)
FADE_MS = 320          # the words crossfade into the ring in their last 320 ms
FADE_STEPS = 8         # ... in this many steps (marker.hpp, the viewer's view.py)
SS = 4                 # supersample, then downscale: smooth edges and text

# --- Colours (the home screen's palette) -------------------------------------
WHITE = (250, 247, 242, 255)     # #FAF7F2, the words
ORANGE = (252, 119, 73, 255)     # #FC7749, the focus colour, the outline and the fill
BG = (18, 19, 24, 217)           # rgba(18, 19, 24, 0.85), the charcoal
TRACK = (250, 247, 242, 56)      # the meter's empty part: warm white at 0.22

# The font's family for drawers that use a font name (cairo in the screen
# image); the file for drawers that can load one (Pillow).
FONT_FAMILY = "sans"
FONT_WEIGHT = "bold"
FONT_FILE = "Quicksand-Bold.ttf"

HERE = os.path.dirname(os.path.abspath(__file__))
FONT_SEARCH = (
    os.environ.get("COUCHDOGS_FONT") or "",
    # The repo's copy (a test or a developer run), the viewer image's copy.
    os.path.join(HERE, "..", "..", "shell", "web", "brand", FONT_FILE),
    os.path.join("/usr/local/share/couchdogs", FONT_FILE),
    os.path.join(HERE, FONT_FILE),
)


def font_file(path=None):
    """The first font file that exists: `path`, $COUCHDOGS_FONT, the repo's or
    the viewer image's. Raises FileNotFoundError with every place tried."""
    for candidate in ((path,) if path else ()) + FONT_SEARCH:
        if candidate and os.path.isfile(candidate):
            return candidate
    raise FileNotFoundError(f"no {FONT_FILE} (looked in {', '.join(p for p in FONT_SEARCH if p)})")


# --- Glyphs ------------------------------------------------------------------
# Every glyph is a list of shapes in the mockup's 64-unit box, so a drawer
# scales the same numbers to its own size. Colours name an entry of COLORS.
#   ("rect", x0, y0, x1, y1, radius, colour)   a rounded rectangle
#   ("ring", cx, cy, radius, width, colour)     an annulus (the join ring)
GLYPH_SHAPES = {
    # A display, for "On the TV" and "On another screen": the words say which.
    "screen": [
        ("rect", 6, 10, 58, 44, 4, "white"),
        ("rect", 11, 15, 53, 39, 1.5, "orange"),
    ],
    # The viewer's "On <device>": the same style, a handheld's body.
    "handheld": [
        ("rect", 2, 16, 62, 48, 12, "white"),
        ("rect", 18, 21, 46, 43, 1.5, "orange"),
    ],
    # Joined to another screen: the ring the owner already knows.
    "ring": [
        ("ring", 32, 32, 18, 7, "orange"),
    ],
}
COLORS = {"white": WHITE, "orange": ORANGE}
BADGE_GLYPH = "ring"
JOINED_WORDS = "On another screen"
TV_WORDS = "On the TV"
LEAVE_WORDS = "Leave"
HOME_WORDS = "Home"


def glyph_shapes(name):
    """The shapes of `name` in the 64-unit box. ValueError for an unknown one."""
    try:
        return GLYPH_SHAPES[name]
    except KeyError:
        raise ValueError(f"no glyph {name!r} (one of {', '.join(sorted(GLYPH_SHAPES))})") from None


def glyph_color(shape):
    """The RGBA of a shape's colour name."""
    return COLORS[shape[-1]]


# --- The look as pure numbers (a test checks the server's copy) --------------

def layout():
    """The numbers the server's marker.hpp repeats, because it draws the art
    without this module: a test compares them with that header."""
    return {
        "art_height": ART_HEIGHT,
        "margin": MARGIN,
        "pill_h": PILL_H,
        "join_top": JOIN_TOP,
        "progress_steps": PROGRESS_STEPS,
        "fade_ms": FADE_MS,
        "fade_steps": FADE_STEPS,
    }


def _ease(t):
    """Smoothstep: the pill grows out of the badge quickly, then settles."""
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def _clamp01(t):
    return min(1.0, max(0.0, t))


# --- Pillow rendering --------------------------------------------------------

def _words(font_path, size, words):
    """The words' font, their width and the offsets that centre the visible box
    on the pill: Quicksand's caps and lowercase do not fill ascent/descent
    evenly, so getbbox is what centres them."""
    from PIL import ImageFont
    font = ImageFont.truetype(font_file(font_path), size)
    left, top, right, bottom = font.getbbox(words)
    return font, right - left, left, top, bottom


def _draw_glyph(draw, name, x, y, size):
    f = size / 64.0
    for shape in glyph_shapes(name):
        color = glyph_color(shape)
        if shape[0] == "rect":
            _, x0, y0, x1, y1, radius, _ = shape
            draw.rounded_rectangle([x + x0 * f, y + y0 * f, x + x1 * f, y + y1 * f],
                                   radius=max(0.0, radius * f), fill=color)
        elif shape[0] == "ring":
            _, cx, cy, radius, width, _ = shape
            draw.ellipse([x + cx * f - radius * f, y + cy * f - radius * f,
                          x + cx * f + radius * f, y + cy * f + radius * f],
                         outline=color, width=max(1, round(width * f)))
        else:  # the format is ours; a new shape kind must be drawn here too
            raise ValueError(f"unknown glyph shape {shape[0]!r}")


def _pill(draw, width, height):
    draw.rounded_rectangle([0, 0, width - 1, height - 1], radius=height / 2,
                           fill=BG, outline=ORANGE, width=BORDER * SS)


def _downscale(image):
    from PIL import Image
    return image.resize((image.width // SS, image.height // SS), Image.LANCZOS)


def render_words(words, glyph="screen", font_path=None, text_px=TEXT_PX):
    """The words pill at ART_HEIGHT: the glyph, then `words` (a PNG for the
    server and the viewer)."""
    from PIL import Image, ImageDraw
    font, words_w, left, top, bottom = _words(font_path, text_px * SS, words)
    height = PILL_H * SS
    glyph_px = GLYPH * SS
    width = (PAD_LEFT + GLYPH + GAP) * SS + words_w + PAD_RIGHT * SS
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    _pill(draw, width, height)
    _draw_glyph(draw, glyph, PAD_LEFT * SS, (height - glyph_px) / 2, glyph_px)
    draw.text(((PAD_LEFT + GLYPH + GAP) * SS - left, (height - (top + bottom)) / 2),
              words, font=font, fill=WHITE)
    return _downscale(image)


def render_badge(glyph=BADGE_GLYPH):
    """The badge at ART_HEIGHT: a round pill with one glyph, no words."""
    from PIL import Image, ImageDraw
    side = PILL_H * SS
    glyph_px = GLYPH * SS
    image = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    _pill(draw, side, side)
    _draw_glyph(draw, glyph, (side - glyph_px) / 2, (side - glyph_px) / 2, glyph_px)
    return _downscale(image)


def render_progress(t, words=LEAVE_WORDS, font_path=None):
    """One frame of a hold, at ART_HEIGHT, `t` from 0 to 1: frame 0 is exactly
    the badge, and by t=1 the ring has grown into the words pill with its meter
    full. The server bakes PROGRESS_STEPS of these and picks the one that
    matches the hold's elapsed time."""
    from PIL import Image, ImageDraw
    t = _clamp01(t)
    font, words_w, left, top, bottom = _words(font_path, PROGRESS_TEXT_PX * SS, words)
    height = PILL_H * SS
    glyph_px = GLYPH * SS
    badge_w = height
    # The badge's glyph sits centred (render_badge), so frame 0 is exactly the
    # badge the stream already shows: the words start after it and never move.
    glyph_x = (badge_w - glyph_px) / 2
    words_x = glyph_x + glyph_px + GAP * SS
    # A little air after the words: the meter is theirs, and the growth must
    # still have "room" left for the words to fade in at the end.
    full_w = words_x + max(words_w * 1.05, TRACK_MIN * SS) + PAD_RIGHT * SS
    # The pill is out of the badge in the first third of the hold; the words
    # and the meter then share the rest. Growing first keeps the words inside
    # the pill (Pillow neither clips nor wraps).
    grow = _ease(min(1.0, t / 0.35))
    width = max(badge_w, round(badge_w + (full_w - badge_w) * grow))
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    _pill(draw, width, height)
    _draw_glyph(draw, BADGE_GLYPH, glyph_x, (height - glyph_px) / 2, glyph_px)
    # The words and the meter arrive once the pill has grown enough to hold
    # them, never before: a plain tap never flashes a "Leave" it was not going
    # to do, and no word is ever cut off by the pill's moving edge.
    # Only once the pill is out of the badge: the words fade in as the meter
    # starts to fill.
    fade = _clamp01((t - 0.35) / 0.20)
    if fade > 0:
        alpha = round(WHITE[3] * fade)
        draw.text((words_x - left, (height - (top + bottom)) / 2 - 2 * SS),
                  words, font=font, fill=(WHITE[0], WHITE[1], WHITE[2], alpha))
        x0 = words_x
        x1 = width - PAD_RIGHT * SS
        y1 = height - PAD_BOTTOM * SS
        y0 = y1 - TRACK_H * SS
        if x1 > x0:
            radius = (y1 - y0) / 2
            draw.rounded_rectangle([x0, y0, x1, y1], radius=radius,
                                   fill=(TRACK[0], TRACK[1], TRACK[2], round(TRACK[3] * fade)))
            fill = _clamp01((t - 0.35) / 0.65)
            if fill > 0:
                draw.rounded_rectangle([x0, y0, x0 + (x1 - x0) * fill, y1], radius=radius,
                                       fill=(ORANGE[0], ORANGE[1], ORANGE[2], round(255 * fade)))
    return _downscale(image)


def render_progress_frames(words=LEAVE_WORDS, font_path=None, steps=PROGRESS_STEPS):
    """Every progress frame, evenly spaced from the badge (0) to full (1)."""
    return [render_progress(i / (steps - 1), words, font_path) for i in range(steps)]


def at_height(image, height):
    """The ART_HEIGHT art scaled to a `height`-tall screen, as every drawer
    scales it (a 720p screen gets two thirds)."""
    if height == ART_HEIGHT:
        return image
    from PIL import Image
    scale = height / ART_HEIGHT
    width = max(1, round(image.width * scale))
    tall = max(1, round(image.height * scale))
    return image.resize((width, tall), Image.LANCZOS)


def pen_offset(size, scale):
    """A cairo drawer's size and stroke rounding: the same numbers the Pillow
    drawer uses, so an outline stays the same weight on the screen."""
    return max(1, round(size * scale))


__all__ = [
    "ART_HEIGHT", "MARGIN", "PILL_H", "BORDER", "PAD_LEFT", "PAD_RIGHT", "GAP", "GLYPH",
    "TEXT_PX", "PROGRESS_TEXT_PX", "PAD_BOTTOM", "TRACK_H", "TRACK_MIN", "PROGRESS_STEPS",
    "SS", "WHITE", "ORANGE", "BG", "TRACK", "FONT_FAMILY", "FONT_WEIGHT", "FONT_FILE",
    "GLYPH_SHAPES", "BADGE_GLYPH", "JOINED_WORDS", "TV_WORDS", "LEAVE_WORDS", "HOME_WORDS",
    "font_file", "glyph_shapes", "glyph_color", "layout", "render_words", "render_badge",
    "render_progress", "render_progress_frames", "at_height", "pen_offset",
]
