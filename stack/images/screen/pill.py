"""The status pill's art: one definition of the look, every drawer uses it (ADR 0033).

A notice on a screen is one pill on the home's logo block, in one of three
states:

    toast     words, a few seconds
    badge     one glyph, the join ring, while joined
    progress  a hold filling up (the ring grows into its words)

A question with answers is never a pill: it is one of the shell's centred
cards (ADR 0027 removed the only prompt over an app).

Where it sits is the logo block at the home's top left (stack/shell/web/shell.css,
#where): a notice with words takes exactly that block's shape (flush with the
left edge, its height, its width, its round right end), opaque, so it covers
the logo instead of mixing with it, and never grows past it: words too long
for the block are set smaller, then cut with an ellipsis; the badge is a round 48 px pill
centred in the block's space left of the dog mark, and the glyph of every words
pill sits at that same centre, so the ring never moves when words grow out of it.
The join ring is a quieter indicator than a notice: it is smaller than it was
(48 px, owner 2026-11-21) and each drawer fades it down to DIM_SHARE of its
opacity DIM_AFTER_MS after it appears, so a device that keeps watching another
screen is not reminded of it all evening.
Every art image is drawn on a canvas whose top left is the screen's top left,
so a drawer places it at (0, 0) and the offsets scale with the art.

The pill is drawn for a 1080p screen and every drawer scales it to its own
height, so it keeps the same share of the picture (two thirds at 720p). The
shell sizes the block in vh for the same reason.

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
import math
import os

# --- Geometry, at a 1080p screen height --------------------------------------
ART_HEIGHT = 1080      # the height every size below is drawn for (marker.hpp)
# The home's logo block (shell.css #where): 8vh tall in the 12vh header, 68vh
# wide whatever the page's name, its dog mark 32vh/3 in from the left edge. A
# test checks these against the CSS.
LOGO_TOP = 21.6
LOGO_H = 86.4
LOGO_SPACE = 115.2     # the block's space left of the dog mark
LOGO_W = 734.4         # 68vh: every notice with words is exactly this wide
# The block's round right end, 1.5vh at 1080p: the radius the shell gives its
# app tiles, store buttons and card rows (shell.css `border-radius: 1.5vh`), so
# a notice reads as one of theirs. The left end stays square: flush with the
# screen's edge. A test checks this against the CSS.
LOGO_R = 16.2
BADGE_CX = LOGO_SPACE / 2           # the badge and every glyph centre here
BADGE_CY = LOGO_TOP + LOGO_H / 2
TEXT_X = LOGO_SPACE    # the words start where the dog mark does
PILL_H = 48            # the badge's diameter (owner: 48, was 72, 2026-11-21)
BORDER = 4
PAD_RIGHT = 36         # after the words, inside the round end
GLYPH = 56             # the 64-unit glyph drawn at 56 px in a words pill
BADGE_GLYPH_PX = 37    # ... and at 37 px in the badge: 56 * 48 / 72, the share of
                       # the 72 px badge the glyph was drawn for, so the ring keeps
                       # the same size relative to the circle it sits in
TEXT_PX = 40           # toast words
PROGRESS_TEXT_PX = 34  # progress words: the meter shares the pill
MIN_TEXT_PX = 28       # long words shrink to this, then lose their end to "…"
WORDS_W = LOGO_W - TEXT_X - PAD_RIGHT  # the room for words inside the block
PAD_BOTTOM = 16        # the meter's bottom above the block's bottom
TRACK_H = 8
PROGRESS_STEPS = 30    # frames the server bakes and picks from (marker.hpp)
FADE_MS = 320          # the words crossfade into the ring in their last 320 ms
FADE_STEPS = 8         # ... in this many steps (marker.hpp, the viewer's view.py)
DIM_AFTER_MS = 10000   # the ring rests at full opacity this long after it appears
DIM_SHARE = 0.4        # then it fades down to this share, over FADE_MS/FADE_STEPS
                       # steps too, and stays there (marker.hpp, view.py). Steps, not
                       # frames, for the same reason as the crossfade
SS = 4                 # supersample, then downscale: smooth edges and text

# --- Colours (the home screen's palette) -------------------------------------
WHITE = (250, 247, 242, 255)     # #FAF7F2, the words
ORANGE = (252, 119, 73, 255)     # #FC7749, the focus colour, the outline and the fill
BG = (18, 19, 24, 255)           # #121318, the page's charcoal, opaque: the logo under
                                 # a notice must not show through its words
TRACK = (88, 87, 89, 255)        # the meter's empty part: warm white at 0.30 over BG,
                                 # flattened to one opaque colour. Translucent (warm
                                 # white at 0.22) read as no track at all over the
                                 # logo (owner, 2026-11-21), and alpha 255 also
                                 # keeps it opaque while the meter fades in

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
    # Its box is 6..58 by 15..49, centred on 32 like every glyph: it used to sit
    # at 10..44, so its icon read 5 px high beside the words at 1080p (owner,
    # 2026-11-21).
    "screen": [
        ("rect", 6, 15, 58, 49, 4, "white"),
        ("rect", 11, 20, 53, 44, 1.5, "orange"),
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
    # A touch-only device's way out of an app (ADR 0048): the three bars a menu
    # is drawn with everywhere, orange like the ring. Its box is 16..48 by
    # 19..45, centred on 32, so it reads at the badge's 37 px.
    "menu": [
        ("rect", 16, 19, 48, 25, 3, "orange"),
        ("rect", 16, 29, 48, 35, 3, "orange"),
        ("rect", 16, 39, 48, 45, 3, "orange"),
    ],
    # A voice take: a microphone, capsule, stand and base, centred on 32.
    "mic": [
        ("rect", 24, 8, 40, 38, 8, "white"),
        ("rect", 30, 44, 34, 54, 1, "white"),
        ("rect", 22, 52, 42, 56, 2, "white"),
    ],
}
COLORS = {"white": WHITE, "orange": ORANGE}
BADGE_GLYPH = "ring"
# The touch menu's badge (ADR 0048): its own glyph, because the ring means
# "joined" and the dog is the brand. Its words fade into it like a join's.
MENU_GLYPH = "menu"
MENU_WORDS = "Menu"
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
        "pill_h": PILL_H,
        "progress_steps": PROGRESS_STEPS,
        "fade_ms": FADE_MS,
        "fade_steps": FADE_STEPS,
        "dim_after_ms": DIM_AFTER_MS,
        "dim_opacity": round(255 * DIM_SHARE),
    }


def _ease(t):
    """Smoothstep: the pill grows out of the badge quickly, then settles."""
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def _clamp01(t):
    return min(1.0, max(0.0, t))


# --- The pill's outline as numbers (every drawer fills these) ---------------
# A box is (left, top, right, bottom, left radius, right radius) at 1080p, on
# the screen: the badge is a circle, a words pill the logo block's shape, its
# left edge past the screen's so only the top, right and bottom border show.

def badge_box():
    r = PILL_H / 2
    return (BADGE_CX - r, BADGE_CY - r, BADGE_CX + r, BADGE_CY + r, r, r)


def tab_box():
    """The logo block's shape: from past the screen's left edge to LOGO_W,
    the block's height and its round right end. Every words pill is this box."""
    return (-BORDER, LOGO_TOP, LOGO_W, LOGO_TOP + LOGO_H, 0.0, LOGO_R)


def glyph_px(box):
    """The glyph's size in `box`: the badge's 37 px, growing to a words pill's
    56 px as a hold grows the pill out of the badge, so a hold's frame 0 is the
    badge itself and the ring never jumps."""
    share = _clamp01(((box[3] - box[1]) - PILL_H) / (LOGO_H - PILL_H))
    return BADGE_GLYPH_PX + (GLYPH - BADGE_GLYPH_PX) * share


def fit(words, size, measure, room=WORDS_W, least=MIN_TEXT_PX):
    """`words` and the font size that fit `room` px at 1080p: `size` when they
    fit, else the largest size down to `least` that does, else `least` with
    the end cut to "…". `measure(text, size)` is the drawer's own width at
    1080p, so Pillow and cairo each fit with their own font."""
    if measure(words, size) <= room:
        return words, size
    for smaller in range(int(size) - 1, int(least) - 1, -1):
        if measure(words, smaller) <= room:
            return words, smaller
    cut = words
    while cut and measure(cut.rstrip() + "…", least) > room:
        cut = cut[:-1]
    return cut.rstrip() + "…", least


def between(a, b, t):
    """The box `t` of the way from `a` to `b` (the badge growing into words)."""
    return tuple(x + (y - x) * t for x, y in zip(a, b))


def progress_shape(t):
    """A hold `t` (0 to 1) of the way through: the pill's box, the words' and meter's opacity, and the meter's
    fill. Every drawer of a hold (the baked art, the overlay) takes these, so
    they grow, fade and fill alike. The pill is out of the badge in the first
    third; the words and the meter then share the rest, so the words never
    arrive before the pill can hold them and a plain tap never flashes a
    "Leave" it was not going to do."""
    t = _clamp01(t)
    full = tab_box()
    grow = _ease(min(1.0, t / 0.35))
    box = between(badge_box(), full, grow) if grow < 1 else full
    return box, _clamp01((t - 0.35) / 0.20), _clamp01((t - 0.35) / 0.65)


def inset(box, by):
    left, top, right, bottom, rl, rr = box
    return (left + by, top + by, right - by, bottom - by, max(0.0, rl - by), max(0.0, rr - by))


def track_color(fade):
    """The meter's empty part at `fade` (0 to 1), as an opaque colour: it is
    blended toward BG as the meter fades in, never drawn with a lower alpha.
    A see-through track showed the logo through it and read as nothing there
    (owner, 2026-11-21), and every drawer takes this, so they fade alike."""
    fade = _clamp01(fade)
    return tuple(round(back + (ahead - back) * fade) for back, ahead in zip(BG, TRACK))


# --- Pillow rendering --------------------------------------------------------

def _words(font_path, size, words):
    """The words fitted to the block (`fit`), their font at SS, and the
    offsets that centre the visible box on the pill: Quicksand's caps and
    lowercase do not fill ascent/descent evenly, so getbbox is what centres
    them."""
    from PIL import ImageFont
    path = font_file(font_path)
    fonts = {}

    def measure(text, px):
        if px not in fonts:
            fonts[px] = ImageFont.truetype(path, px * SS)
        left, _, right, _ = fonts[px].getbbox(text)
        return (right - left) / SS

    words, px = fit(words, size, measure)
    measure(words, px)
    font = fonts[px]
    left, top, right, bottom = font.getbbox(words)
    return words, font, left, top, bottom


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


def _fill_box(draw, box, color):
    """A box with its own left and right radii, as two plain rounded
    rectangles: the left part with the left radius, and the right end with the
    right one. Where they meet, the smaller left arc lies inside the right end,
    so the union is exactly the box."""
    left, top, right, bottom, rl, rr = (v * SS for v in box)
    rr = min(rr, (right - left) / 2, (bottom - top) / 2)
    rl = min(rl, rr)
    draw.rounded_rectangle([right - 2 * rr, top, right, bottom], radius=rr, fill=color)
    draw.rounded_rectangle([left, top, max(right - rr + rl, left + 2 * rl), bottom], radius=rl, fill=color)


def _pill(draw, box):
    # The border is the box in orange, the inside the box made smaller: both
    # opaque, so no edge shows through.
    _fill_box(draw, box, ORANGE)
    _fill_box(draw, inset(box, BORDER), BG)


def _canvas(box):
    """A canvas from the screen's top left to the box's far corner, supersampled."""
    from PIL import Image, ImageDraw
    width = math.ceil(box[2])
    height = math.ceil(box[3])
    image = Image.new("RGBA", (width * SS, height * SS), (0, 0, 0, 0))
    return image, ImageDraw.Draw(image)


def _downscale(image):
    from PIL import Image
    return image.resize((image.width // SS, image.height // SS), Image.LANCZOS)


def _glyph_at_centre(draw, name, size):
    half = size / 2
    _draw_glyph(draw, name, (BADGE_CX - half) * SS, (BADGE_CY - half) * SS, size * SS)


def render_words(words, glyph="screen", font_path=None, text_px=TEXT_PX):
    """The words pill at ART_HEIGHT: the logo block's shape with the glyph in
    the badge's place, then `words` (a PNG for the server and the viewer)."""
    words, font, left, top, bottom = _words(font_path, text_px, words)
    box = tab_box()
    image, draw = _canvas(box)
    _pill(draw, box)
    _glyph_at_centre(draw, glyph, GLYPH)
    draw.text((TEXT_X * SS - left, BADGE_CY * SS - (top + bottom) / 2), words, font=font, fill=WHITE)
    return _downscale(image)


def render_badge(glyph=BADGE_GLYPH):
    """The badge at ART_HEIGHT: a small round pill with one glyph, no words,
    centred in the logo block's space left of the dog mark."""
    box = badge_box()
    image, draw = _canvas(box)
    _pill(draw, box)
    _glyph_at_centre(draw, glyph, glyph_px(box))
    return _downscale(image)


def render_progress(t, words=LEAVE_WORDS, font_path=None):
    """One frame of a hold, at ART_HEIGHT, `t` from 0 to 1: frame 0 is exactly
    the badge, and by t=1 the ring has grown into the logo block's shape with
    the words and the meter full. The server bakes PROGRESS_STEPS of these and
    picks the one that matches the hold's elapsed time."""
    words, font, left, top, bottom = _words(font_path, PROGRESS_TEXT_PX, words)
    box, fade, fill = progress_shape(t)
    image, draw = _canvas(box)
    _pill(draw, box)
    _glyph_at_centre(draw, BADGE_GLYPH, glyph_px(box))
    if fade > 0:
        alpha = round(WHITE[3] * fade)
        draw.text((TEXT_X * SS - left, (BADGE_CY - 8) * SS - (top + bottom) / 2),
                  words, font=font, fill=(WHITE[0], WHITE[1], WHITE[2], alpha))
        x0 = TEXT_X * SS
        x1 = (box[2] - PAD_RIGHT) * SS
        y1 = (box[3] - PAD_BOTTOM) * SS
        y0 = y1 - TRACK_H * SS
        if x1 > x0:
            radius = (y1 - y0) / 2
            draw.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=track_color(fade))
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
    "ART_HEIGHT", "LOGO_TOP", "LOGO_H", "LOGO_SPACE", "LOGO_W", "LOGO_R", "BADGE_CX", "BADGE_CY", "TEXT_X",
    "PILL_H", "BORDER", "PAD_RIGHT", "GLYPH", "BADGE_GLYPH_PX",
    "TEXT_PX", "PROGRESS_TEXT_PX", "MIN_TEXT_PX", "WORDS_W", "PAD_BOTTOM", "TRACK_H", "PROGRESS_STEPS",
    "DIM_AFTER_MS", "DIM_SHARE",
    "SS", "WHITE", "ORANGE", "BG", "TRACK", "FONT_FAMILY", "FONT_WEIGHT", "FONT_FILE",
    "GLYPH_SHAPES", "BADGE_GLYPH", "MENU_GLYPH", "MENU_WORDS", "JOINED_WORDS", "TV_WORDS", "LEAVE_WORDS", "HOME_WORDS",
    "font_file", "glyph_shapes", "glyph_color", "layout", "badge_box", "tab_box", "glyph_px", "fit",
    "between", "inset", "track_color", "progress_shape", "render_words", "render_badge",
    "render_progress", "render_progress_frames", "at_height", "pen_offset",
]
