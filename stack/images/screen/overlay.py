#!/usr/bin/python3
"""couchdogs-overlay: the status pill over whatever a screen shows (ADR 0033).

    couchdogs-overlay daemon                      the one long-running drawer
    couchdogs-overlay toast  <text> <seconds>
    couchdogs-overlay badge  ring
    couchdogs-overlay progress <label> <seconds>
    couchdogs-overlay level <label> <0..1> <seconds>
    couchdogs-overlay listen <label> <seconds>
    couchdogs-overlay pick <letters> <index> <seconds>
    couchdogs-overlay cancel | clear

The daemon binds `couchdogs-overlay.sock` in the screen's run directory and
draws one pill exactly over the shell's logo block, the same place and shape as the
marker the server blends into a guest's stream. Every notice is one datagram, so there
is no process per toast: the runner writes a JSON object to the socket (or runs
this script's command line, which sends the same datagram) and the running GTK
window updates.

    {"op": "toast", "text": "...", "seconds": 4}
    {"op": "badge", "glyph": "ring"}
    {"op": "progress", "label": "Home", "seconds": 1.0}
    {"op": "level", "label": "Volume", "value": 0.45, "seconds": 2}
    {"op": "listen", "label": "Listening…", "seconds": 12}
                              a voice take: the mic glyph breathes while it
                              shows, and its label changes as the take moves on
    {"op": "pick", "letters": "abc2", "index": 1, "seconds": 1}
                              a remote's multi-tap key: the letters it
                              cycles through, the one it would type marked
    {"op": "menu", "items": [{"id": "leave", "text": "Leave"}], "seconds": 6}
                              the join ring's menu, or the touch menu on a
                              device's own screen (Back, Home, Close; ADR 0048,
                              ADR 0049): a chip per item, and each chip's box in
                              the frame file for the server to hit-test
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

A question with answers is not a notice: it is one of the shell's centred
cards. ADR 0027 removed the only prompt over an app, so there is no prompt op.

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
MAX_LETTERS = 12  # a multi-tap key's letters (padd's MULTI_TAP has at most 8)
MAX_PROGRESS = 10
# The pill's menu (ADR 0033, ADR 0048, ADR 0049): at most four chips, and only
# these ids. The frame format leaves room for four; the runner sends at most
# three.
MENU_IDS = ("back", "leave", "close", "home")
MAX_MENU_ITEMS = 4
MAX_MENU_TEXT = 40
MAX_LISTEN_LABEL = 40  # a take's words: Listening…, Writing…, then the words
SOCKET_NAME = "couchdogs-overlay.sock"
# A device screen's notices, for the server to blend into that device's own
# stream (ADR 0036): no window there, so nothing reaches the capture a guest
# watches. The server reads the same layout (stack/server/src/notice_frame.hpp).
FRAME_NAME = "couchdogs-overlay.frame"
FRAME_MAGIC = b"CDNOTE01"          # files an older overlay wrote, no items
FRAME_MAGIC_V2 = b"CDNOTE02"       # the same frame, then the menu's item boxes
# magic, root width, root height, x, y, width, height, stride, reserved
FRAME_HEADER = struct.Struct("<8sIIiiIIII")
# After the pixels of a v2 frame: the item count, then `id` ASCII zero-padded
# to 16 bytes and its box in root pixels.
FRAME_COUNT = struct.Struct("<I")
FRAME_ITEM = struct.Struct("<16siiII")
FRAME_MAX_SIDE = 8192
MAX_DATAGRAM = 4096
# The fallback for `docker exec`, which does not see the XDG_RUNTIME_DIR the
# screen entrypoint exports.
RUN_DIR = "/run/couchdogs"
FADE_IN = 0.15   # s
FADE_OUT = 0.20  # s
BREATHE_PERIOD = 1.2  # s: a voice take's mic between half and full opacity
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


def message(op, text="", seconds=0.0, glyph="ring", label="", value=0.0, letters="", index=0,
            items=()):
    """One notice as the datagram's dict, already validated. KeyError or
    ValueError when it is not one, so a caller (and the tests) hear it."""
    if op == "toast":
        if not isinstance(text, str) or not text or _seconds(seconds, MAX_SECONDS) is None:
            raise ValueError("a toast needs text and seconds")
        return {"op": "toast", "text": text, "seconds": float(seconds)}
    if op == "badge":
        pill.glyph_shapes(glyph)  # unknown glyphs are refused
        return {"op": "badge", "glyph": glyph}
    if op == "progress":
        if not isinstance(label, str) or not label or _seconds(seconds, MAX_PROGRESS) is None:
            raise ValueError("progress needs a label and seconds")
        return {"op": "progress", "label": label, "seconds": float(seconds)}
    if op == "level":
        if not isinstance(label, str) or not label or _seconds(seconds, MAX_SECONDS) is None:
            raise ValueError("a level needs a label and seconds")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError("a level's value is 0 to 1")
        return {"op": "level", "label": label, "value": float(value), "seconds": float(seconds)}
    if op == "listen":
        if not isinstance(label, str) or not 0 < len(label) <= MAX_LISTEN_LABEL \
                or _seconds(seconds, MAX_SECONDS) is None:
            raise ValueError("a listen needs a label and seconds")
        return {"op": "listen", "label": label, "seconds": float(seconds)}
    if op == "pick":
        if not isinstance(letters, str) or not 0 < len(letters) <= MAX_LETTERS \
                or _seconds(seconds, MAX_SECONDS) is None:
            raise ValueError("a pick needs letters and seconds")
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(letters):
            raise ValueError("a pick's index is one of its letters")
        return {"op": "pick", "letters": letters, "index": index, "seconds": float(seconds)}
    if op == "menu":
        if _seconds(seconds, MAX_SECONDS) is None:
            raise ValueError("a menu needs seconds")
        if not isinstance(items, (list, tuple)) or not 0 < len(items) <= MAX_MENU_ITEMS:
            raise ValueError(f"a menu needs one to {MAX_MENU_ITEMS} items")
        checked = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("a menu item is an id and text")
            item_id, words = item.get("id"), item.get("text")
            if not isinstance(item_id, str) or item_id not in MENU_IDS:
                raise ValueError(f"a menu id is one of {', '.join(MENU_IDS)}")
            if not isinstance(words, str) or not 0 < len(words) <= MAX_MENU_TEXT:
                raise ValueError(f"a menu item's text is 1 to {MAX_MENU_TEXT} characters")
            checked.append({"id": item_id, "text": words})
        return {"op": "menu", "items": checked, "seconds": float(seconds)}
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
    return message(parsed.get("op"), text=parsed.get("text", ""), seconds=parsed.get("seconds", 0),
                   glyph=parsed.get("glyph", "ring"), label=parsed.get("label", ""),
                   value=parsed.get("value", 0.0), letters=parsed.get("letters", ""),
                   index=parsed.get("index", 0), items=parsed.get("items", ()))


class Notice:
    """What shows, and since when. `until` is when a toast ends (it
    fades out just before); a progress notice fills until its start plus its
    duration and then goes, unless the runner cancels it sooner."""

    __slots__ = ("kind", "text", "glyph", "label", "started", "duration", "until", "value", "index",
                 "items")

    def __init__(self, kind="none", text="", glyph="ring", label="",
                 started=0.0, duration=0.0, until=None, value=0.0, index=0, items=()):
        self.kind = kind
        self.text = text
        self.glyph = glyph
        self.label = label
        self.started = started
        self.duration = duration
        self.until = until
        self.value = value
        self.index = index
        self.items = items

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
    if op == "badge":
        return Notice("badge", glyph=msg.get("glyph", "ring"), started=now)
    if op == "progress":
        return Notice("progress", label=msg["label"], started=now,
                      duration=msg["seconds"], until=now + msg["seconds"])
    if op == "level":
        # Each press of a volume key sends one: a level that still shows keeps
        # its start, so the pill stays put and only its bar and words change.
        started = notice.started if notice.kind == "level" and now < notice.until else now
        return Notice("level", label=msg["label"], value=msg["value"], started=started,
                      until=now + msg["seconds"])
    if op == "listen":
        # A take moves Listening… -> Writing… -> the words in one pill: keep its
        # start while it shows, as a level does, so only the words change.
        started = notice.started if notice.kind == "listen" and now < notice.until else now
        return Notice("listen", label=msg["label"], started=started,
                      until=now + msg["seconds"])
    if op == "pick":
        # Each tap of the key sends one, as a volume key does: the pill stays
        # put and only the marked letter moves.
        started = notice.started if notice.kind == "pick" and now < notice.until else now
        return Notice("pick", text=msg["letters"], index=msg["index"], started=started,
                      until=now + msg["seconds"])
    if op == "menu":
        # A menu fades out like a toast: the runner opens it for a few seconds
        # and the server tells it nothing while it is up.
        return Notice("menu", items=tuple((item["id"], item["text"]) for item in msg["items"]),
                      started=now, until=now + msg["seconds"])
    return NONE  # cancel and clear


def progress(notice: Notice, now: float) -> float:
    """How full the meter is, 0 to 1."""
    if notice.kind != "progress" or notice.duration <= 0:
        return 0.0
    return min(1.0, max(0.0, (now - notice.started) / notice.duration))


def breathe(notice: Notice, now: float) -> float:
    """The mic's opacity while a take shows: half to full and back every
    BREATHE_PERIOD, starting full, so a screen that is only listening still
    looks alive. Every other notice's glyph is fully opaque."""
    if notice.kind != "listen":
        return 1.0
    phase = 2 * math.pi * (now - notice.started) / BREATHE_PERIOD
    return 0.75 + 0.25 * math.cos(phase)


def alpha(notice: Notice, now: float) -> float:
    """The pill's opacity: fades in, stays, fades out before a toast ends. A badge and a progress stay fully opaque until they go."""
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
    if notice.kind == "listen":
        # The mic breathes while the take shows: a still pill would freeze it.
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

def encode_frame(root_w, root_h, x, y, width, height, stride, pixels, items=()) -> bytes:
    """One notice frame: the header, then `height` rows of `stride` bytes of
    cairo ARGB32 (premultiplied B, G, R, A in memory) for the pill's box at
    (x, y) on a root `root_w` x `root_h`, then the item count and boxes (v2).
    Pure, so the layout is tested here."""
    for name, value in (("root width", root_w), ("root height", root_h),
                        ("width", width), ("height", height)):
        if not 0 < value <= FRAME_MAX_SIDE:
            raise ValueError(f"{name} {value} is out of range")
    if stride < width * 4:
        raise ValueError(f"stride {stride} is shorter than a row")
    size = stride * height
    if len(pixels) < size:
        raise ValueError(f"{len(pixels)} bytes of pixels, {size} needed")
    if len(items) > MAX_MENU_ITEMS:
        raise ValueError(f"{len(items)} items, {MAX_MENU_ITEMS} at most")
    trailer = FRAME_COUNT.pack(len(items))
    for item_id, ix, iy, iw, ih in items:
        raw = item_id.encode("ascii")
        if not 0 < len(raw) <= 16:
            raise ValueError(f"item id {item_id!r} is not 1 to 16 ASCII bytes")
        trailer += FRAME_ITEM.pack(raw, ix, iy, iw, ih)
    return FRAME_HEADER.pack(FRAME_MAGIC_V2, root_w, root_h, x, y, width, height,
                             stride, 0) + bytes(pixels[:size]) + trailer


def decode_frame(data: bytes) -> dict:
    """encode_frame's inverse (the server has its own; this one is for tests
    and for a person looking at a frame file). A CDNOTE01 file still reads,
    with no items."""
    magic, root_w, root_h, x, y, width, height, stride, _ = FRAME_HEADER.unpack_from(data)
    if magic not in (FRAME_MAGIC, FRAME_MAGIC_V2):
        raise ValueError("not a notice frame")
    start = FRAME_HEADER.size
    end = start + stride * height
    items = []
    if magic == FRAME_MAGIC_V2:
        (count,) = FRAME_COUNT.unpack_from(data, end)
        pos = end + FRAME_COUNT.size
        for _ in range(count):
            raw, ix, iy, iw, ih = FRAME_ITEM.unpack_from(data, pos)
            pos += FRAME_ITEM.size
            items.append((raw.split(b"\0", 1)[0].decode("ascii"), ix, iy, iw, ih))
    return {"root": (root_w, root_h), "at": (x, y), "size": (width, height),
            "stride": stride, "pixels": data[start:end], "items": items}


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


def fit_words(cr, words, px, scale, room=pill.WORDS_W):
    """`words` and their size in screen px, fitted to `room` (the block by
    default) with this drawer's own font (pill.fit, measured at 1080p)."""
    def measure(text, size):
        cr.set_font_size(size * scale)
        return cr.text_extents(text).x_advance / scale
    words, size = pill.fit(words, px, measure, room=room)
    return words, size * scale


def draw_words(cr, words, size, x, centre_y):
    """`words` from `x`, their visible ink centred on `centre_y`. cairo's
    y_bearing is the (negative) distance from the baseline up to the ink's
    top, so the baseline is the ink's top minus it."""
    cr.set_font_size(size)
    extents = cr.text_extents(words)
    cr.move_to(x, centre_y - extents.height / 2 - extents.y_bearing)
    cr.show_text(words)


def draw_meter(cr, box, scale, dx, text_x, fade, fill):
    """The bar under a pill's words: a hold's filling meter, a volume's level."""
    x1 = (box[2] - pill.PAD_RIGHT) * scale + dx
    y1 = (box[3] - pill.PAD_BOTTOM) * scale
    y0 = y1 - pill.TRACK_H * scale
    radius = (y1 - y0) / 2
    if x1 <= text_x:
        return
    rounded(cr, text_x, y0, x1 - text_x, y1 - y0, radius)
    # Opaque at any `fade` (pill.track_color): a see-through track
    # showed the logo under it and read as no track at all.
    cr.set_source_rgba(*_rgba(pill.track_color(fade)))
    cr.fill()
    if fill > 0:
        rounded(cr, text_x, y0, (x1 - text_x) * fill, y1 - y0, radius)
        cr.set_source_rgba(*_rgba(pill.ORANGE, fade))
        cr.fill()


def draw_pill(cr, w, h, notice, now, scale):
    """The notice in the logo block's place, scaled to a screen `h` tall: the
    same shapes and numbers as the server's baked art (pill.py), drawn here
    with cairo. A words notice is exactly the block's shape, opaque, so the
    logo under it never shows through, and its words shrink to fit it; the badge is the round pill centred in
    the block's space left of the dog mark."""
    cr.select_font_face(pill.FONT_FAMILY, 0, 1)  # normal slant, bold weight
    dx = slide(notice, now) * scale
    text_x = pill.TEXT_X * scale + dx
    if notice.kind == "badge":
        fill_pill(cr, pill.badge_box(), scale, dx)
        # The glyph shrinks with the badge (pill.glyph_px): a smaller ring.
        size = pill.glyph_px(pill.badge_box()) * scale
        draw_glyph(cr, notice.glyph, pill.BADGE_CX * scale - size / 2 + dx,
                   pill.BADGE_CY * scale - size / 2, size)
        return
    if notice.kind == "progress":
        box, fade, fill = pill.progress_shape(progress(notice, now))
        fill_pill(cr, box, scale, dx)
        # ... and grows back to a words pill's glyph as the hold grows the pill,
        # so the first frame of a hold is the badge the ring was.
        size = pill.glyph_px(box) * scale
        draw_glyph(cr, pill.BADGE_GLYPH, pill.BADGE_CX * scale - size / 2 + dx,
                   pill.BADGE_CY * scale - size / 2, size)
        if fade <= 0:
            return
        if notice.label:
            words, size = fit_words(cr, notice.label, pill.PROGRESS_TEXT_PX, scale)
            cr.set_source_rgba(*_rgba(pill.WHITE, fade))
            draw_words(cr, words, size, text_x, (pill.BADGE_CY - 8) * scale)
        draw_meter(cr, box, scale, dx, text_x, fade, fill)
        return
    if notice.kind == "level":
        # A volume: the words and a bar standing at the value, in the hold's
        # meter (the same box, track and fill), but full size from the start.
        box = pill.tab_box()
        fill_pill(cr, box, scale, dx)
        size = pill.glyph_px(box) * scale
        draw_glyph(cr, pill.BADGE_GLYPH, pill.BADGE_CX * scale - size / 2 + dx,
                   pill.BADGE_CY * scale - size / 2, size)
        words, size = fit_words(cr, notice.label, pill.PROGRESS_TEXT_PX, scale)
        cr.set_source_rgba(*_rgba(pill.WHITE))
        draw_words(cr, words, size, text_x, (pill.BADGE_CY - 8) * scale)
        draw_meter(cr, box, scale, dx, text_x, 1.0, notice.value)
        return
    if notice.kind == "listen":
        # A voice take: the words pill with a mic that breathes, so a screen
        # that has heard nothing yet still looks alive.
        box = pill.tab_box()
        fill_pill(cr, box, scale, dx)
        size = pill.GLYPH * scale
        draw_glyph(cr, "mic", pill.BADGE_CX * scale - size / 2 + dx,
                   pill.BADGE_CY * scale - size / 2, size,
                   scale_alpha=breathe(notice, now))
        words, size = fit_words(cr, notice.label, pill.TEXT_PX, scale)
        cr.set_source_rgba(*_rgba(pill.WHITE))
        draw_words(cr, words, size, text_x, pill.BADGE_CY * scale)
        return
    if notice.kind == "pick":
        draw_pick(cr, notice, scale, dx, text_x)
        return
    if notice.kind == "menu":
        draw_menu(cr, notice, scale, dx, w, h)
        return
    # A toast: the block's shape, its words fitted inside.
    fill_pill(cr, pill.tab_box(), scale, dx)
    glyph = pill.GLYPH * scale
    draw_glyph(cr, "screen", pill.BADGE_CX * scale - glyph / 2 + dx,
               pill.BADGE_CY * scale - glyph / 2, glyph)
    if notice.text:
        words, size = fit_words(cr, notice.text, pill.TEXT_PX, scale)
        cr.set_source_rgba(*_rgba(pill.WHITE))
        draw_words(cr, words, size, text_x, pill.BADGE_CY * scale)


def pick_chars(letters: str) -> list[str]:
    """A pick's letters as drawn: a space would be invisible, so it is the
    open box a phone shows for it."""
    return ["\u2423" if ch == " " else ch for ch in letters]


def draw_pick(cr, notice, scale, dx, text_x):
    """A multi-tap key: its letters in a row on one baseline, the one a
    pause would type in orange, the others dimmed."""
    box = pill.tab_box()
    fill_pill(cr, box, scale, dx)
    size = pill.glyph_px(box) * scale
    draw_glyph(cr, pill.BADGE_GLYPH, pill.BADGE_CX * scale - size / 2 + dx,
               pill.BADGE_CY * scale - size / 2, size)
    chars = pick_chars(notice.text)
    words, size = fit_words(cr, " ".join(chars), pill.TEXT_PX, scale)
    cr.set_font_size(size)
    extents = cr.text_extents(words)
    cr.move_to(text_x, pill.BADGE_CY * scale - extents.height / 2 - extents.y_bearing)
    for i, ch in enumerate(chars):
        if i:
            cr.show_text(" ")
        if i == notice.index:
            cr.set_source_rgba(*_rgba(pill.ORANGE))
        else:
            cr.set_source_rgba(*_rgba(pill.WHITE, 0.5))
        cr.show_text(ch)


# The menu's chips, at 1080p: from the words' start to the block's right
# inset, equal widths with a gap, and inset from the block's top and bottom so
# each chip reads as a tile inside it.
MENU_GAP = 16
MENU_INSET = 12
CHIP_PAD_X = 20


def menu_boxes(notice, w, h):
    """Where each menu item's chip sits, in root pixels: (id, x, y, width,
    height). Pure arithmetic, no cairo, and draw_menu draws from it, so the
    server's hit areas cannot drift from what a tap sees. The pill scales
    with the picture's height, so `w` is unused."""
    scale = h / pill.ART_HEIGHT
    box = pill.tab_box()
    count = len(notice.items)
    if not count:
        return []
    # The words' x rounded up to a whole pixel: no box starts left of it once
    # scaled, and every edge snaps to the same grid at any screen size.
    left = math.ceil(pill.TEXT_X)
    right = box[2] - pill.PAD_RIGHT
    chip_w = (right - left - MENU_GAP * (count - 1)) / count
    top = box[1] + MENU_INSET
    bottom = box[3] - MENU_INSET
    boxes = []
    for i, (item_id, _text) in enumerate(notice.items):
        x0 = left + i * (chip_w + MENU_GAP)
        x1 = x0 + chip_w
        boxes.append((item_id,
                      round(x0 * scale), round(top * scale),
                      round(x1 * scale) - round(x0 * scale),
                      round(bottom * scale) - round(top * scale)))
    return boxes


def draw_menu(cr, notice, scale, dx, w, h):
    """The pill's menu: the block, its badge glyph, and one chip per item with
    its words fitted inside. The join menu keeps the ring; the touch-only menu
    (Home first, ADR 0048) uses the menu bars, the badge it grew from. The boxes
    come from menu_boxes, the same arithmetic the frame writes."""
    box = pill.tab_box()
    fill_pill(cr, box, scale, dx)
    size = pill.glyph_px(box) * scale
    glyph = pill.MENU_GLYPH if any(item_id == "home" for item_id, _ in notice.items) else pill.BADGE_GLYPH
    draw_glyph(cr, glyph, pill.BADGE_CX * scale - size / 2 + dx,
               pill.BADGE_CY * scale - size / 2, size)
    for (_item_id, text), (_box_id, x, y, chip_w, chip_h) in zip(notice.items,
                                                                menu_boxes(notice, w, h)):
        rounded(cr, x + dx, y, chip_w, chip_h, pill.LOGO_R * scale)
        # The meter's track, opaque: a see-through chip showed the logo under
        # it and read as no chip at all.
        cr.set_source_rgba(*_rgba(pill.TRACK))
        cr.fill()
        room = chip_w / scale - 2 * CHIP_PAD_X
        words, size = fit_words(cr, text, pill.TEXT_PX, scale, room=room)
        cr.set_source_rgba(*_rgba(pill.WHITE))
        # Centre the fitted words in the chip. CHIP_PAD_X is only the minimum
        # side margin the fit leaves, not where the words start.
        words_px = text_width(cr, size, words)
        draw_words(cr, words, size, x + (chip_w - words_px) / 2 + dx, y + chip_h / 2)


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
    items = menu_boxes(notice, w, h) if notice.kind == "menu" else ()
    return encode_frame(w, h, x, y, image.get_width(), image.get_height(),
                        image.get_stride(), image.get_data(), items=items)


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
    "badge": "couchdogs-overlay badge ring",
    "progress": "couchdogs-overlay progress <label> <seconds>",
    "level": "couchdogs-overlay level <label> <0..1> <seconds>",
    "listen": "couchdogs-overlay listen <label> <seconds>",
    "pick": "couchdogs-overlay pick <letters> <index> <seconds>",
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
        if op == "badge" and len(argv) == 2:
            return message("badge", glyph=argv[1])
        if op == "progress" and len(argv) == 3:
            return message("progress", label=argv[1], seconds=argv[2])
        if op == "level" and len(argv) == 4:
            return message("level", label=argv[1], value=float(argv[2]), seconds=argv[3])
        if op == "listen" and len(argv) == 3:
            return message("listen", label=argv[1], seconds=argv[2])
        if op == "pick" and len(argv) == 4:
            return message("pick", letters=argv[1], index=int(argv[2]), seconds=argv[3])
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
