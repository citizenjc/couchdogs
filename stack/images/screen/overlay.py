#!/usr/bin/python3
"""couchdogs-overlay: the status pill over whatever a screen shows (ADR 0033).

    couchdogs-overlay daemon                      the one long-running drawer
    couchdogs-overlay toast  <text> <seconds>
    couchdogs-overlay prompt <text> <seconds>
    couchdogs-overlay badge  ring
    couchdogs-overlay progress <label> <seconds>
    couchdogs-overlay cancel | clear

The daemon binds `couchdogs-overlay.sock` in the screen's run directory and
draws one pill in the shell's logo block, the same place and shape as the
marker the server blends into a guest's stream. Every notice is one datagram, so there
is no process per toast: the runner writes a JSON object to the socket (or runs
this script's command line, which sends the same datagram) and the running GTK
window updates.

    {"op": "toast", "text": "...", "seconds": 4}
    {"op": "prompt", "text": "...", "seconds": 20, "keys": [["A", "Yes"], ["B", "No"]]}
    {"op": "badge", "glyph": "ring"}
    {"op": "progress", "label": "Home", "seconds": 1.0}
    {"op": "cancel"}          the progress is over; nothing left to show
    {"op": "clear"}           whatever shows goes

The look, the words' font and every size are stack/images/screen/pill.py: the
same module draws the PNGs the server and the viewer show, so all three look
alike (the overlay draws with cairo, from the same shapes). Animations are
short and cheap: the pill fades and slides in, a progress meter fills from the
one start message (the drawer follows the clock, no per-frame messages), and
the window is unmapped when nothing shows (after one empty frame: Gamescope
keeps an unmapped overlay's last buffer on screen), so Gamescope is never left
drawing an idle animation. Never more than one window: a newer notice replaces the old.

Window recipe (found in ADR 0019's spike): a normal window the size of the X
root, depth 32 RGBA visual, tagged STEAM_OVERLAY = 1 after realize. Gamescope
then draws it over the app and leaves focus on the app. An override-redirect
popup was not drawn at all, so do not "simplify" to one. The size is set by
hand on every show: Gamescope scales an overlay's buffer to fill the screen
and never resized our window, so with GTK's fullscreen() it stayed at GTK's
default 200x200 and every pill came out upscaled about five times (seen on
the TV, 2026-11-19).

Where a notice shows (ADR 0036): a screen's notices belong to that screen's
own output only. The TV maps the window above, and HDMI shows it; our
Gamescope build keeps the overlay out of the PipeWire capture, so a device
that joined the TV never reads the TV's notices (it read "Laptop joined").
A device screen (SCREEN_BACKEND=headless) maps no window: each frame of the
pill goes to `couchdogs-overlay.frame` in the run directory (encode_frame),
replaced in one rename and removed when nothing shows, and the server blends
it into that device's own stream.

GTK is imported only inside run(), so the state machine, the validation and the
socket can be tested where GTK is not installed.
"""
import json
import math
import os
import signal
import socket
import struct
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pill  # noqa: E402

MAX_SECONDS = 60
MAX_PROGRESS = 10
SOCKET_NAME = "couchdogs-overlay.sock"
# A device screen's notices, for the server to blend into that device's own
# stream (ADR 0036): no window there, so nothing reaches the capture a guest
# watches. The server reads the same layout (stack/server/src/notice_frame.hpp).
FRAME_NAME = "couchdogs-overlay.frame"
FRAME_MAGIC = b"CDNOTE01"
# magic, root width, root height, x, y, width, height, stride, reserved
FRAME_HEADER = struct.Struct("<8sIIiiIIII")
FRAME_MAX_SIDE = 8192
MAX_DATAGRAM = 4096
# The fallback for `docker exec`, which does not see the XDG_RUNTIME_DIR the
# screen entrypoint exports.
RUN_DIR = "/run/couchdogs"
FADE_IN = 0.15   # s
FADE_OUT = 0.20  # s
SLIDE = 10       # px at 1080p: the pill comes in from the left
FRAME_MS = 33    # the drawer's tick while something shows
CLEAR_MS = 150   # an empty frame shows this long before the window unmaps
FADE_OUT_TAIL = FADE_OUT + 0.05  # how long a finished notice stays mapped


def run_dir() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or RUN_DIR)


def socket_path() -> Path:
    return run_dir() / SOCKET_NAME


def frame_path() -> Path:
    return run_dir() / FRAME_NAME


# --- The notice state machine (pure: no GTK, no clock) -----------------------

def _seconds(value, most):
    if isinstance(value, bool):  # JSON true is not a duration
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    # `0 < s` is false for nan; inf fails the upper bound.
    return seconds if 0 < seconds <= most else None


def message(op, text="", seconds=0.0, glyph="ring", keys=(), label=""):
    """One notice as the datagram's dict, already validated. KeyError or
    ValueError when it is not one, so a caller (and the tests) hear it."""
    if op == "toast":
        if not isinstance(text, str) or not text or _seconds(seconds, MAX_SECONDS) is None:
            raise ValueError("a toast needs text and seconds")
        return {"op": "toast", "text": text, "seconds": float(seconds)}
    if op == "prompt":
        if not isinstance(text, str) or not text or _seconds(seconds, MAX_SECONDS) is None:
            raise ValueError("a prompt needs text and seconds")
        chips = []
        for key, name in keys:
            if not isinstance(key, str) or not isinstance(name, str) or not key:
                raise ValueError("a prompt's keys are pairs of strings")
            chips.append([key, name])
        return {"op": "prompt", "text": text, "seconds": float(seconds), "keys": chips}
    if op == "badge":
        pill.glyph_shapes(glyph)  # unknown glyphs are refused
        return {"op": "badge", "glyph": glyph}
    if op == "progress":
        if not isinstance(label, str) or not label or _seconds(seconds, MAX_PROGRESS) is None:
            raise ValueError("progress needs a label and seconds")
        return {"op": "progress", "label": label, "seconds": float(seconds)}
    if op in ("cancel", "clear"):
        return {"op": op}
    raise ValueError(f"no notice op {op!r}")


def parse(data) -> dict:
    """A datagram (bytes or str) as a message. Raises for anything else."""
    if isinstance(data, bytes):
        data = data.decode("utf-8")
    parsed = json.loads(data)
    if not isinstance(parsed, dict):
        raise ValueError("a notice is a JSON object")
    op = parsed.get("op")
    keys = parsed.get("keys", ())
    if not isinstance(keys, (list, tuple)):
        raise ValueError("keys is a list of pairs")
    return message(op, text=parsed.get("text", ""), seconds=parsed.get("seconds", 0),
                   glyph=parsed.get("glyph", "ring"), keys=keys, label=parsed.get("label", ""))


class Notice:
    """What shows, and since when. `until` is when a toast or prompt ends (it
    fades out just before); a progress notice fills until its start plus its
    duration and then goes, unless the runner cancels it sooner."""

    __slots__ = ("kind", "text", "glyph", "keys", "label", "started", "duration", "until")

    def __init__(self, kind="none", text="", glyph="ring", keys=(), label="",
                 started=0.0, duration=0.0, until=None):
        self.kind = kind
        self.text = text
        self.glyph = glyph
        self.keys = tuple(tuple(k) for k in keys)
        self.label = label
        self.started = started
        self.duration = duration
        self.until = until

    def __eq__(self, other):
        return isinstance(other, Notice) and all(
            getattr(self, name) == getattr(other, name) for name in self.__slots__)

    def __repr__(self):
        return (f"Notice({self.kind!r}, text={self.text!r}, label={self.label!r}, "
                f"started={self.started:.3f}, duration={self.duration:.3f}, until={self.until})")


NONE = Notice()


def apply(notice: Notice, msg: dict, now: float) -> Notice:
    """The notice after `msg` at `now`. A new notice starts its animation; a
    cancel or a clear ends whatever showed."""
    op = msg["op"]
    if op == "toast":
        return Notice("toast", text=msg["text"], started=now,
                      until=now + msg["seconds"])
    if op == "prompt":
        return Notice("prompt", text=msg["text"], keys=msg.get("keys", ()), started=now,
                      until=now + msg["seconds"])
    if op == "badge":
        return Notice("badge", glyph=msg.get("glyph", "ring"), started=now)
    if op == "progress":
        return Notice("progress", label=msg["label"], started=now,
                      duration=msg["seconds"], until=now + msg["seconds"])
    return NONE  # cancel and clear


def progress(notice: Notice, now: float) -> float:
    """How full the meter is, 0 to 1."""
    if notice.kind != "progress" or notice.duration <= 0:
        return 0.0
    return min(1.0, max(0.0, (now - notice.started) / notice.duration))


def alpha(notice: Notice, now: float) -> float:
    """The pill's opacity: fades in, stays, fades out before a toast or prompt
    ends. A badge and a progress stay fully opaque until they go."""
    if notice.kind == "none":
        return 0.0
    fade_in = min(1.0, (now - notice.started) / FADE_IN) if FADE_IN > 0 else 1.0
    if notice.until is None:
        return fade_in
    left = notice.until - now
    if left <= 0:
        return 0.0
    if notice.kind == "progress":
        return fade_in
    return fade_in * min(1.0, left / FADE_OUT)


def visible(notice: Notice, now: float) -> bool:
    """Whether the window has anything to draw (and so must be mapped)."""
    if notice.kind == "none":
        return False
    if notice.until is None:
        return True
    return now < notice.until + (FADE_OUT_TAIL if notice.kind != "progress" else 0)


def slide(notice: Notice, now: float) -> float:
    """The pill's horizontal offset at 1080p: slides in from the left
    and out to it again, on a smooth curve."""
    if notice.kind == "none":
        return 0.0
    t = min(1.0, max(0.0, (now - notice.started) / FADE_IN)) if FADE_IN > 0 else 1.0
    in_at = 1 - (t * t * (3 - 2 * t))
    out = 0.0
    if notice.until is not None:
        left = notice.until - now
        if left < FADE_OUT:
            out = 1 - min(1.0, max(0.0, left / FADE_OUT))
    return -SLIDE * max(in_at, out)


def next_frame(notice: Notice, now: float) -> float | None:
    """Seconds until the drawer has to draw again: one frame while the pill
    moves (fading, sliding, a meter filling), the wait until it moves again
    while it stands still (a toast between its fade in and out), None when
    nothing will change by itself. Gamescope redraws, and every stream of the
    screen encodes, each frame the overlay draws, so a still pill asks for
    none."""
    frame = FRAME_MS / 1000
    if not visible(notice, now):
        return None
    if now < notice.started + FADE_IN:
        return frame
    if notice.kind == "badge" or notice.until is None:
        return None
    if notice.kind == "progress":
        return frame if now < notice.until else None
    fade_out_at = notice.until - FADE_OUT
    return fade_out_at - now if now < fade_out_at else frame


def settled(notice: Notice, now: float) -> bool:
    """True when nothing will change by itself: no timer is needed then."""
    return next_frame(notice, now) is None


# --- The socket --------------------------------------------------------------

def encode(msg: dict) -> bytes:
    return json.dumps(msg, separators=(",", ":")).encode("utf-8")


def bind(path: Path | None = None) -> socket.socket:
    """The datagram socket the runner sends to, mode 0777, and a stale file
    unlinked first (a restart would otherwise block bind for ever).

    0777 is not a boundary, and not meant as one: the runner and every app on
    this screen run as uid 1000, and they already share this run directory and
    the X display (an app can draw over its own screen). A tighter mode would
    keep no app out."""
    path = path or socket_path()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    sock.bind(str(path))
    os.chmod(path, 0o777)
    return sock


def send(msg: dict, path: Path | None = None) -> bool:
    """Send one notice to the screen's daemon. Never raises: a notice is a
    courtesy, and the join or action it announces has already happened."""
    path = path or socket_path()
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        sock.setblocking(False)  # a hung daemon loses the notice, never the caller
        try:
            sock.sendto(encode(msg), str(path))
        finally:
            sock.close()
        return True
    except OSError:
        return False


# --- The frame file (a device screen's notices) -------------------------------

def encode_frame(root_w, root_h, x, y, width, height, stride, pixels) -> bytes:
    """One notice frame: the header, then `height` rows of `stride` bytes of
    cairo ARGB32 (premultiplied B, G, R, A in memory) for the pill's box at
    (x, y) on a root `root_w` x `root_h`. Pure, so the layout is tested here."""
    for name, value in (("root width", root_w), ("root height", root_h),
                        ("width", width), ("height", height)):
        if not 0 < value <= FRAME_MAX_SIDE:
            raise ValueError(f"{name} {value} is out of range")
    if stride < width * 4:
        raise ValueError(f"stride {stride} is shorter than a row")
    size = stride * height
    if len(pixels) < size:
        raise ValueError(f"{len(pixels)} bytes of pixels, {size} needed")
    return FRAME_HEADER.pack(FRAME_MAGIC, root_w, root_h, x, y, width, height,
                             stride, 0) + bytes(pixels[:size])


def decode_frame(data: bytes) -> dict:
    """encode_frame's inverse (the server has its own; this one is for tests
    and for a person looking at a frame file)."""
    magic, root_w, root_h, x, y, width, height, stride, _ = FRAME_HEADER.unpack_from(data)
    if magic != FRAME_MAGIC:
        raise ValueError("not a notice frame")
    start = FRAME_HEADER.size
    return {"root": (root_w, root_h), "at": (x, y), "size": (width, height),
            "stride": stride, "pixels": data[start:start + stride * height]}


def publish(data: bytes, path: Path | None = None) -> None:
    """Replace the frame file in one rename: the server never reads half a
    frame."""
    path = path or frame_path()
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def unpublish(path: Path | None = None) -> None:
    """No notice: no file. The server then draws nothing of ours."""
    try:
        (path or frame_path()).unlink()
    except FileNotFoundError:
        pass


# --- Drawing with cairo (inside the daemon) ----------------------------------

def rounded(cr, x, y, w, h, r):
    r = max(0.0, min(r, w / 2, h / 2))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _rgba(color, alpha=1.0):
    return (color[0] / 255.0, color[1] / 255.0, color[2] / 255.0, color[3] / 255.0 * alpha)


def draw_glyph(cr, name, x, y, size, scale_alpha=1.0):
    """One glyph from pill.GLYPH_SHAPES, in the module's 64-unit box."""
    f = size / 64.0
    for shape in pill.glyph_shapes(name):
        color = _rgba(pill.glyph_color(shape), scale_alpha)
        if shape[0] == "rect":
            _, x0, y0, x1, y1, radius, _ = shape
            rounded(cr, x + x0 * f, y + y0 * f, (x1 - x0) * f, (y1 - y0) * f, radius * f)
            cr.set_source_rgba(*color)
            cr.fill()
        elif shape[0] == "ring":
            _, cx, cy, radius, width, _ = shape
            cr.set_line_width(max(1.0, width * f))
            cr.set_source_rgba(*color)
            cr.arc(x + cx * f, y + cy * f, radius * f, 0, 2 * math.pi)
            cr.stroke()
        else:
            raise ValueError(f"unknown glyph shape {shape[0]!r}")


def text_width(cr, size, words):
    cr.set_font_size(size)
    return cr.text_extents(words).width


def box_path(cr, box, scale, dx=0.0):
    """A pill.py box (left, top, right, bottom, left radius, right radius at
    1080p) as a cairo path, scaled and moved `dx` px to the right."""
    left, top, right, bottom, rl, rr = (v * scale for v in box)
    left += dx
    right += dx
    rr = max(0.0, min(rr, (right - left) / 2, (bottom - top) / 2))
    rl = max(0.0, min(rl, rr))
    cr.new_sub_path()
    cr.arc(right - rr, top + rr, rr, -math.pi / 2, 0)
    cr.arc(right - rr, bottom - rr, rr, 0, math.pi / 2)
    cr.arc(left + rl, bottom - rl, rl, math.pi / 2, math.pi)
    cr.arc(left + rl, top + rl, rl, math.pi, 3 * math.pi / 2)
    cr.close_path()


def fill_pill(cr, box, scale, dx):
    # As pill.py's _pill: the box in orange, then the box made smaller in the
    # opaque background, so the border is exact and nothing under shows.
    box_path(cr, box, scale, dx)
    cr.set_source_rgba(*_rgba(pill.ORANGE))
    cr.fill()
    box_path(cr, pill.inset(box, max(1.0, pill.BORDER * scale) / scale), scale, dx)
    cr.set_source_rgba(*_rgba(pill.BG))
    cr.fill()


def draw_words(cr, words, size, x, centre_y):
    """`words` from `x`, their visible ink centred on `centre_y`. cairo's
    y_bearing is the (negative) distance from the baseline up to the ink's
    top, so the baseline is the ink's top minus it."""
    cr.set_font_size(size)
    extents = cr.text_extents(words)
    cr.move_to(x, centre_y - extents.height / 2 - extents.y_bearing)
    cr.show_text(words)


def draw_pill(cr, w, h, notice, now, scale):
    """The notice in the logo block's place, scaled to a screen `h` tall: the
    same shapes and numbers as the server's baked art (pill.py), drawn here
    with cairo. A words notice takes the whole block's shape, opaque, so the
    logo under it never shows through; the badge is the round pill centred in
    the block's space left of the dog mark."""
    cr.select_font_face(pill.FONT_FAMILY, 0, 1)  # normal slant, bold weight
    dx = slide(notice, now) * scale
    glyph = pill.GLYPH * scale
    glyph_x = pill.BADGE_CX * scale - glyph / 2 + dx
    glyph_y = pill.BADGE_CY * scale - glyph / 2
    text_x = pill.TEXT_X * scale + dx
    if notice.kind == "badge":
        fill_pill(cr, pill.badge_box(), scale, dx)
        draw_glyph(cr, notice.glyph, glyph_x, glyph_y, glyph)
        return
    if notice.kind == "progress":
        cr.set_font_size(pill.PROGRESS_TEXT_PX * scale)
        words_w = cr.text_extents(notice.label).width / scale
        box, fade, fill = pill.progress_shape(progress(notice, now), words_w)
        fill_pill(cr, box, scale, dx)
        draw_glyph(cr, pill.BADGE_GLYPH, glyph_x, glyph_y, glyph)
        if fade <= 0:
            return
        if notice.label:
            cr.set_source_rgba(*_rgba(pill.WHITE, fade))
            draw_words(cr, notice.label, pill.PROGRESS_TEXT_PX * scale, text_x,
                       (pill.BADGE_CY - 8) * scale)
        x1 = (box[2] - pill.PAD_RIGHT) * scale + dx
        y1 = (box[3] - pill.PAD_BOTTOM) * scale
        y0 = y1 - pill.TRACK_H * scale
        radius = (y1 - y0) / 2
        if x1 > text_x:
            rounded(cr, text_x, y0, x1 - text_x, y1 - y0, radius)
            cr.set_source_rgba(*_rgba(pill.TRACK, fade))
            cr.fill()
            if fill > 0:
                rounded(cr, text_x, y0, (x1 - text_x) * fill, y1 - y0, radius)
                cr.set_source_rgba(*_rgba(pill.ORANGE, fade))
                cr.fill()
        return
    # A toast or a prompt: the block's shape, as wide as its words need.
    cr.set_font_size(pill.TEXT_PX * scale)
    body_w = cr.text_extents(notice.text).width / scale
    chips = []
    if notice.kind == "prompt":
        cr.set_font_size(26 * scale)
        for key, label in notice.keys:
            chips.append((f"{key} {label}", cr.text_extents(f"{key} {label}").width / scale + 36))
        body_w = max(body_w, sum(c[1] for c in chips) + 16 * max(0, len(chips) - 1))
    # A prompt's key chips sit under its words: a taller block, the only one.
    height = pill.LOGO_H + (48 if chips else 0)
    fill_pill(cr, pill.tab_box(pill.tab_width(body_w), height), scale, dx)
    draw_glyph(cr, "screen", glyph_x, glyph_y, glyph)
    if notice.text:
        cr.set_source_rgba(*_rgba(pill.WHITE))
        draw_words(cr, notice.text, pill.TEXT_PX * scale, text_x, pill.BADGE_CY * scale)
    cx = text_x
    cy = (pill.LOGO_TOP + pill.LOGO_H - 8) * scale
    for words, chip_w in chips:
        rounded(cr, cx, cy, chip_w * scale, 40 * scale, 20 * scale)
        cr.set_source_rgba(*_rgba(pill.WHITE, 0.18))
        cr.fill()
        cr.set_source_rgba(*_rgba(pill.WHITE))
        cr.set_font_size(26 * scale)
        cr.move_to(cx + 18 * scale, cy + 28 * scale)
        cr.show_text(words)
        cx += (chip_w + 16) * scale


def render(notice, now, w, h):
    """The pill as it shows now, cut to its own box: (x, y, image) with the
    fade baked into the image's alpha, or None when nothing shows. The TV's
    window and a device's frame file both take this image, so a notice looks
    the same on HDMI and in a stream."""
    import cairo
    opacity = alpha(notice, now)
    if opacity <= 0:
        return None
    recording = cairo.RecordingSurface(cairo.CONTENT_COLOR_ALPHA, None)
    draw_pill(cairo.Context(recording), w, h, notice, now, h / pill.ART_HEIGHT)
    ink_x, ink_y, ink_w, ink_h = recording.ink_extents()
    # A words pill starts past the screen's left edge (only its top, right
    # and bottom border show), so the cut stops at the screen.
    left, top = max(0, math.floor(ink_x)), max(0, math.floor(ink_y))
    width = max(1, math.ceil(ink_x + ink_w) - left)
    height = max(1, math.ceil(ink_y + ink_h) - top)
    image = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    cr = cairo.Context(image)
    cr.set_source_surface(recording, -left, -top)
    cr.paint_with_alpha(opacity)
    image.flush()
    return left, top, image


def paint(cr, w, h, notice, now):
    """The whole frame: transparent, then the pill with its animation."""
    import cairo
    cr.set_operator(cairo.OPERATOR_CLEAR)
    cr.paint()
    cr.set_operator(cairo.OPERATOR_OVER)
    shown = render(notice, now, w, h)
    if shown is None:
        return
    x, y, image = shown
    cr.set_source_surface(image, x, y)
    cr.paint()


def frame_bytes(notice, now, w, h) -> bytes | None:
    """The frame file's contents for a root `w` x `h`, or None for no notice."""
    shown = render(notice, now, w, h)
    if shown is None:
        return None
    x, y, image = shown
    return encode_frame(w, h, x, y, image.get_width(), image.get_height(),
                        image.get_stride(), image.get_data())


# --- The daemon --------------------------------------------------------------

def headless() -> bool:
    """A device's screen (SCREEN_BACKEND=headless, inherited from the screen's
    entrypoint): its notices go to the frame file, not to a window."""
    return os.environ.get("SCREEN_BACKEND", "drm") == "headless"


def run(sock: socket.socket | None = None) -> int:
    """Bind the socket, show notices and answer them until SIGTERM. Imports
    GTK here, so everything above is testable without a display.

    The TV (drm) maps a window over the app: HDMI shows it, and the patched
    Gamescope leaves it out of the capture a guest watches (ADR 0036). A
    device screen (headless) maps nothing: its notices are frames in the frame
    file, which the server blends into that device's own stream only."""
    os.environ.setdefault("DISPLAY", ":0")
    os.environ.setdefault("GDK_BACKEND", "x11")
    import subprocess
    import time

    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, GLib, Gtk

    state = {"notice": NONE, "timer": None, "shown": False, "cleared": False}
    sock = sock or bind()
    to_file = headless()

    def root_size():
        root = Gdk.Screen.get_default().get_root_window()
        return root.get_width(), root.get_height()

    def log_size(size):
        if state.get("size") != size:
            state["size"] = size
            where = "frames" if to_file else "window"
            print(f"couchdogs-overlay: {where} {size[0]}x{size[1]}", file=sys.stderr, flush=True)

    if to_file:
        # A frame left by a daemon that died would stay in the stream for good.
        unpublish()
        win = None
    else:
        win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        win.set_title("couchdogs-overlay")
        win.set_decorated(False)
        win.set_accept_focus(False)  # focus stays on the app
        visual = win.get_screen().get_rgba_visual()
        if visual is not None:
            win.set_visual(visual)
        win.set_app_paintable(True)

        def on_draw(widget, cr):
            paint(cr, widget.get_allocated_width(), widget.get_allocated_height(),
                  state["notice"], time.monotonic())
            return False

        win.connect("draw", on_draw)

        def tag(_widget):
            # Gamescope draws windows tagged STEAM_OVERLAY above the app. The
            # tag goes on after realize, when the window has its XID.
            xid = win.get_window().get_xid()
            subprocess.run(["xprop", "-id", str(xid), "-f", "STEAM_OVERLAY", "32c",
                            "-set", "STEAM_OVERLAY", "1"], check=False)

        win.connect("realize", tag)
        win.realize()

    def fit():
        """The window at the root's size and corner."""
        size = root_size()
        win.move(0, 0)
        win.resize(*size)
        log_size(size)

    def publish_now(now):
        size = root_size()
        log_size(size)
        data = frame_bytes(state["notice"], now, *size)
        try:
            if data is None:
                unpublish()
            else:
                publish(data)
        except OSError as e:
            print(f"couchdogs-overlay: no frame: {e}", file=sys.stderr, flush=True)

    def tick():
        """One animation step: redraw, hide when the notice is over, and wake
        again only when the pill next moves (next_frame), so Gamescope (or the
        server) has no idle or still frames to take."""
        state["timer"] = None
        now = time.monotonic()
        notice = state["notice"]
        if not visible(notice, now):
            if to_file:
                if state["shown"]:
                    unpublish()
                    state["shown"] = False
            elif state["shown"] and not state["cleared"]:
                # Gamescope keeps showing an overlay's last buffer after the
                # window unmaps (a "Home" pill stayed over the home for good,
                # 2026-11-20), so the last buffer has to be an empty one: draw
                # it, give Gamescope a few frames to take it, then unmap.
                state["cleared"] = True
                win.queue_draw()
                state["timer"] = GLib.timeout_add(CLEAR_MS, tick)
            elif state["shown"]:
                win.hide()
                state["shown"] = False
            return False
        state["cleared"] = False
        if to_file:
            publish_now(now)
            state["shown"] = True
        else:
            if not state["shown"]:
                fit()
                win.show_all()
                state["shown"] = True
            win.queue_draw()
        wait = next_frame(notice, now)
        if wait is not None:
            state["timer"] = GLib.timeout_add(max(1, round(wait * 1000)), tick)
        return False

    def wake():
        # A new notice animates from now: a timer waiting out a still toast
        # would start it late.
        if state["timer"] is not None:
            GLib.source_remove(state["timer"])
        state["timer"] = GLib.timeout_add(FRAME_MS, tick)

    def on_readable(_fd, _condition):
        try:
            data = sock.recv(MAX_DATAGRAM)
        except OSError:
            return True
        try:
            msg = parse(data)
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
            print(f"couchdogs-overlay: dropped a notice: {e}", file=sys.stderr)
            return True
        state["notice"] = apply(state["notice"], msg, time.monotonic())
        wake()
        return True

    # An IOChannel watch: PyGObject has no GLib.unix_fd_add (the C name), and
    # the daemon died on it at start on the TV.
    GLib.io_add_watch(GLib.IOChannel.unix_new(sock.fileno()), GLib.PRIORITY_DEFAULT,
                      GLib.IO_IN, on_readable)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: Gtk.main_quit() or False)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: Gtk.main_quit() or False)
    Gtk.main()
    sock.close()
    if to_file:
        unpublish()
    return 0


# --- The command line (a client of the daemon, for a person or a test) --------

USAGE = {
    "daemon": "couchdogs-overlay daemon",
    "toast": "couchdogs-overlay toast <text> <seconds>",
    "prompt": "couchdogs-overlay prompt <text> <seconds>",
    "badge": "couchdogs-overlay badge ring",
    "progress": "couchdogs-overlay progress <label> <seconds>",
    "cancel": "couchdogs-overlay cancel",
    "clear": "couchdogs-overlay clear",
}


def usage() -> None:
    for line in USAGE.values():
        print(line, file=sys.stderr)
    sys.exit(2)


def cli_message(argv):
    """argv after the program name as a validated message, or exit 2."""
    if not argv or argv[0] not in USAGE:
        usage()
    op = argv[0]
    if op == "daemon" and len(argv) == 1:
        return {"op": "daemon"}
    try:
        if op == "toast" and len(argv) == 3:
            return message("toast", text=argv[1], seconds=argv[2])
        if op == "prompt" and len(argv) == 3:
            return message("prompt", text=argv[1], seconds=argv[2],
                           keys=(("A", "Yes"), ("B", "No")))
        if op == "badge" and len(argv) == 2:
            return message("badge", glyph=argv[1])
        if op == "progress" and len(argv) == 3:
            return message("progress", label=argv[1], seconds=argv[2])
        if op in ("cancel", "clear") and len(argv) == 1:
            return message(op)
    except (ValueError, KeyError):
        pass
    usage()


def main(argv) -> None:
    msg = cli_message(argv)
    if msg["op"] == "daemon":
        sys.exit(run())
    if not send(msg):
        print(f"couchdogs-overlay: no daemon on {socket_path()}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
