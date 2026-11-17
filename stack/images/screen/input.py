#!/usr/bin/python3
"""couchdogs-input: a device's mouse, keyboard and touch into a screen's X apps (ADR 0028).

The server turns Moonlight's input packets into one JSON object per datagram and
sends them to `input.sock` in the runtime dir of the screen the device is
watching (beside that screen's `pipewire-0`):

    {"op":"abs","x":0.5,"y":0.25}                 pointer to a fraction of the screen
    {"op":"rel","dx":-3,"dy":8}                   pointer by pixels (shows the cursor)
    {"op":"button","button":1,"down":true}        Moonlight's 1..5 (left, middle, right, X1, X2)
    {"op":"scroll","dy":120}                      Moonlight units, 120 = one notch, up is positive
    {"op":"hscroll","dx":-120}
    {"op":"key","vk":65,"down":true}              a Windows virtual-key code
    {"op":"text","text":"hello"}                  up to 32 characters
    {"op":"touch","id":1,"event":"down","x":0.5,"y":0.5}
    {"op":"release"}                              let go of every button and key

Events are injected with XTest into the screen's Xwayland, because device
screens run Gamescope's headless backend, which has no libinput: a uinput mouse
or touchscreen never reaches the X apps there. The whole point of touch is
"tap = click" in Plex, Steam, YouTube, ES-DE and the home screen.

Gamescope draws no cursor into the capture, so relative motion (Moonlight's
trackpad mode) gets one from a GTK window with an empty input shape: the arrow
shows over the app while the pointer moves, clicks pass through it, and it is
unmapped 3 s after the last move so the overlay slot is free for a toast. The
pointer a touch leaves behind is not drawn: the finger already says where it is.

The X backend and the touch state machine are separate from the socket and from
GTK, so the tests run them with a fake keyboard and no display.

Never logged: keys, text, coordinates. A bad datagram logs one line per kind.
"""
import json
import math
import os
import socket
import sys
from pathlib import Path

# The screen's run directory: the volume the server and the screen share. Not
# XDG_RUNTIME_DIR only, because a run without it still has to work.
RUN_DIR = "/run/couchdogs"
SOCKET_NAME = "input.sock"
# One JSON object per datagram, and the server never sends more than this.
MAX_DATAGRAM = 4096
# Moonlight's UTF8_TEXT_PACKET holds 32 bytes.
MAX_TEXT = 32
# Moonlight's wheel: one notch is 120, positive up (moonlight-common-c LI_WHEEL_DELTA).
NOTCH = 120
# A finger that moves this fraction of the screen diagonal is dragging, not
# tapping. Small enough for a shaky thumb, large enough that a tap does not drag.
SLOP = 0.015
# Scrolling: one notch per this fraction of the screen's height (and width).
SCROLL_STEP = 0.05
# How long the drawn cursor stays after the last relative move.
CURSOR_HIDE_MS = 3000

# Moonlight's button numbers are 1 to 5; X's are 1, 2, 3 then 8 and 9 (X1, X2).
BUTTONS = {1: 1, 2: 2, 3: 3, 4: 8, 5: 9}

# Windows virtual-key codes to X keysym names. Letters and digits are ranges
# built below; everything else Moonlight's keyboard can send is named here.
VK_KEYSYMS = {
    0x08: "BackSpace", 0x09: "Tab", 0x0D: "Return", 0x10: "Shift_L", 0x11: "Control_L",
    0x12: "Alt_L", 0x13: "Pause", 0x14: "Caps_Lock", 0x1B: "Escape", 0x20: "space",
    0x21: "Prior", 0x22: "Next", 0x23: "End", 0x24: "Home", 0x25: "Left", 0x26: "Up",
    0x27: "Right", 0x28: "Down", 0x2C: "Print", 0x2D: "Insert", 0x2E: "Delete",
    0x5B: "Super_L", 0x5C: "Super_R", 0x5D: "Menu", 0x6A: "KP_Multiply", 0x6B: "KP_Add",
    0x6C: "KP_Separator", 0x6D: "KP_Subtract", 0x6E: "KP_Decimal", 0x6F: "KP_Divide",
    0x90: "Num_Lock", 0x91: "Scroll_Lock",
    0xA0: "Shift_L", 0xA1: "Shift_R", 0xA2: "Control_L", 0xA3: "Control_R",
    0xA4: "Alt_L", 0xA5: "Alt_R",
    0xBA: "semicolon", 0xBB: "equal", 0xBC: "comma", 0xBD: "minus", 0xBE: "period",
    0xBF: "slash", 0xC0: "grave", 0xDB: "bracketleft", 0xDC: "backslash",
    0xDD: "bracketright", 0xDE: "apostrophe",
}
# 0x30..0x39 are the digits and 0x41..0x5A are the letters; X names a letter by
# its lowercase keysym, which is also what a keyboard's unshifted level holds.
VK_KEYSYMS.update({code: chr(code) for code in range(0x30, 0x3A)})
VK_KEYSYMS.update({code: chr(code).lower() for code in range(0x41, 0x5B)})
VK_KEYSYMS.update({0x60 + digit: f"KP_{digit}" for digit in range(10)})
VK_KEYSYMS.update({0x70 + index: f"F{index + 1}" for index in range(12)})


def log(message: str) -> None:
    print(f"couchdogs-input: {message}", file=sys.stderr, flush=True)


def socket_path() -> Path:
    # The screen entrypoint exports XDG_RUNTIME_DIR as /run/couchdogs for
    # Gamescope; a run without it (or a test) uses the same place.
    return Path(os.environ.get("XDG_RUNTIME_DIR") or RUN_DIR) / SOCKET_NAME


def keysym_for(char: str) -> int:
    """The keysym a character types: Latin-1 is its code point, the rest is
    Unicode's 0x01000000 + code point range (as xdotool and Xlib do it)."""
    code = ord(char)
    return code if 0x20 <= code <= 0xFF else 0x01000000 + code


def number(value):
    """A JSON number as a float, or None for anything else (a bool is not one)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def integer(value):
    """A JSON integer, or None (a bool, a float or a string is not one)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


class XTestBackend:
    """XTest and the keyboard map, through Xlib. Needs DISPLAY."""

    def __init__(self):
        import ctypes

        self.ctypes = ctypes
        self.x11 = ctypes.CDLL("libX11.so.6")
        self.xtst = ctypes.CDLL("libXtst.so.6")
        x11 = self.x11
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XFlush.argtypes = [ctypes.c_void_p]
        x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XDefaultScreen.argtypes = [ctypes.c_void_p]
        x11.XDefaultScreen.restype = ctypes.c_int
        x11.XDisplayWidth.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XDisplayWidth.restype = ctypes.c_int
        x11.XDisplayHeight.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XDisplayHeight.restype = ctypes.c_int
        x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
        x11.XStringToKeysym.restype = ctypes.c_ulong
        x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XKeysymToKeycode.restype = ctypes.c_ubyte
        x11.XDisplayKeycodes.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int),
                                         ctypes.POINTER(ctypes.c_int)]
        x11.XGetKeyboardMapping.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_int,
                                           ctypes.POINTER(ctypes.c_int)]
        x11.XGetKeyboardMapping.restype = ctypes.POINTER(ctypes.c_ulong)
        x11.XChangeKeyboardMapping.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                               ctypes.POINTER(ctypes.c_ulong), ctypes.c_int]
        x11.XFree.argtypes = [ctypes.c_void_p]
        self.xtst.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                                   ctypes.c_int, ctypes.c_ulong]
        self.xtst.XTestFakeRelativeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                                           ctypes.c_int, ctypes.c_ulong]
        self.xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int,
                                                   ctypes.c_ulong]
        self.xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int,
                                                ctypes.c_ulong]
        self.display = x11.XOpenDisplay(os.environ.get("DISPLAY", ":0").encode())
        if not self.display:
            raise RuntimeError("cannot open the X display")
        self.screen = x11.XDefaultScreen(self.display)

    def screen_size(self):
        return (self.x11.XDisplayWidth(self.display, self.screen),
                self.x11.XDisplayHeight(self.display, self.screen))

    def move_abs(self, x: int, y: int) -> None:
        self.xtst.XTestFakeMotionEvent(self.display, self.screen, x, y, 0)
        self.x11.XFlush(self.display)

    def move_rel(self, dx: int, dy: int) -> None:
        self.xtst.XTestFakeRelativeMotionEvent(self.display, dx, dy, 0)
        self.x11.XFlush(self.display)

    def button(self, xbutton: int, down: bool) -> None:
        self.xtst.XTestFakeButtonEvent(self.display, xbutton, 1 if down else 0, 0)
        self.x11.XFlush(self.display)

    def key(self, keycode: int, down: bool) -> None:
        self.xtst.XTestFakeKeyEvent(self.display, keycode, 1 if down else 0, 0)
        self.x11.XFlush(self.display)

    def keysym(self, name: str) -> int:
        return int(self.x11.XStringToKeysym(name.encode()))

    def keycode_for(self, keysym: int) -> int:
        return int(self.x11.XKeysymToKeycode(self.display, keysym))

    def levels(self, keycode: int):
        """The keysyms a keycode produces, level by level (shift is every odd one)."""
        per = self.ctypes.c_int()
        keysyms = self.x11.XGetKeyboardMapping(self.display, keycode, 1,
                                               self.ctypes.byref(per))
        if not keysyms:
            return ()
        count = per.value
        values = tuple(int(keysyms[index]) for index in range(count))
        self.x11.XFree(self.ctypes.cast(keysyms, self.ctypes.c_void_p))
        return values

    def keycode_range(self):
        low, high = self.ctypes.c_int(), self.ctypes.c_int()
        self.x11.XDisplayKeycodes(self.display, self.ctypes.byref(low), self.ctypes.byref(high))
        return low.value, high.value

    def spare_keycode(self) -> int:
        """A keycode with no keysym at all, for typing a character the keyboard
        does not have (xdotool's way). 0 when every keycode is taken."""
        low, high = self.keycode_range()
        for keycode in range(high, low - 1, -1):
            if not any(self.levels(keycode)):
                return keycode
        return 0

    def remap(self, keycode: int, keysyms) -> None:
        values = (self.ctypes.c_ulong * len(keysyms))(*keysyms)
        self.x11.XChangeKeyboardMapping(self.display, keycode, len(keysyms), values, 1)
        self.x11.XSync(self.display, 0)


class Input:
    """What a datagram does to the screen, without X and without GTK.

    `backend` is XTestBackend, or a fake with the same methods in the tests;
    `cursor` is the drawn pointer (GtkCursor), or None. Coordinates in datagrams
    are fractions of the screen; the backend gets pixels.
    """

    def __init__(self, backend, cursor=None):
        self.backend = backend
        self.cursor = cursor
        self.width, self.height = backend.screen_size()
        self.pointer = (self.width / 2.0, self.height / 2.0)
        self.buttons = set()  # X button numbers held
        self.keys = set()  # virtual-key codes held
        self.scroll_v = 0.0  # Moonlight scroll units held back
        self.scroll_h = 0.0
        self.keycodes = {}
        for vk, name in VK_KEYSYMS.items():
            code = backend.keycode_for(backend.keysym(name))
            if code:
                # Resolved once: the only remapping this daemon does is on a
                # spare keycode, so a key's own keycode never changes.
                self.keycodes[vk] = code
        self.shift_keycode = backend.keycode_for(backend.keysym("Shift_L"))
        self.touch = Touch(self)

    # --- primitives the touch gesture uses ---------------------------------

    def move_abs(self, x: float, y: float) -> None:
        x = min(max(x, 0.0), self.width - 1.0)
        y = min(max(y, 0.0), self.height - 1.0)
        self.pointer = (x, y)
        self.backend.move_abs(round(x), round(y))
        self.hide_cursor()  # a finger or an absolute jump leaves the arrow wrong

    def press_button(self, xbutton: int) -> None:
        if xbutton in self.buttons:
            return
        self.backend.button(xbutton, True)
        self.buttons.add(xbutton)

    def release_button(self, xbutton: int) -> None:
        if xbutton not in self.buttons:
            return
        self.backend.button(xbutton, False)
        self.buttons.discard(xbutton)

    def scroll_units(self, vertical: float = 0.0, horizontal: float = 0.0) -> None:
        """Moonlight wheel units; a whole notch is one X button press."""
        self.scroll_v = self._notches(self.scroll_v + vertical, 4, 5)
        self.scroll_h = self._notches(self.scroll_h + horizontal, 7, 6)

    def _notches(self, pending: float, positive: int, negative: int) -> float:
        while abs(pending) >= NOTCH:
            button = positive if pending > 0 else negative
            self.press_button(button)
            self.release_button(button)
            pending -= NOTCH if pending > 0 else -NOTCH
        return pending  # the remainder waits for the next datagram

    def show_cursor(self) -> None:
        if self.cursor is not None:
            self.cursor.show(self.pointer[0], self.pointer[1])

    def hide_cursor(self) -> None:
        if self.cursor is not None:
            self.cursor.hide()

    def type_char(self, char: str) -> None:
        keysym = keysym_for(char)
        code = self.backend.keycode_for(keysym)
        if not code:
            spare = self.backend.spare_keycode()
            if not spare:
                return
            # No key on this keyboard types the character: give it a spare
            # keycode for the moment of the press, then put it back.
            self.backend.remap(spare, (keysym,))
            try:
                self.backend.key(spare, True)
                self.backend.key(spare, False)
            finally:
                self.backend.remap(spare, (0,))
            return
        levels = self.backend.levels(code)
        # Odd levels need shift ("a" is level 0, "A" level 1).
        shift = keysym in levels and levels.index(keysym) % 2 == 1 and bool(self.shift_keycode)
        if shift:
            self.backend.key(self.shift_keycode, True)
        self.backend.key(code, True)
        self.backend.key(code, False)
        if shift:
            self.backend.key(self.shift_keycode, False)

    # --- datagrams ----------------------------------------------------------

    def feed(self, op: dict) -> bool:
        """One datagram as a JSON object: True when it was understood."""
        name = op.get("op")
        handler = getattr(self, "_op_" + name, None) if isinstance(name, str) else None
        if handler is None:
            return False
        handler(op)
        return True

    def _op_abs(self, op):
        x, y = number(op.get("x")), number(op.get("y"))
        if x is None or y is None:
            return
        self.move_abs(min(max(x, 0.0), 1.0) * self.width, min(max(y, 0.0), 1.0) * self.height)

    def _op_rel(self, op):
        dx, dy = integer(op.get("dx")), integer(op.get("dy"))
        if dx is None or dy is None:
            return
        self.backend.move_rel(dx, dy)
        x = min(max(self.pointer[0] + dx, 0.0), self.width - 1.0)
        y = min(max(self.pointer[1] + dy, 0.0), self.height - 1.0)
        self.pointer = (x, y)
        self.show_cursor()

    def _op_button(self, op):
        button = integer(op.get("button"))
        down = op.get("down")
        if button not in BUTTONS or not isinstance(down, bool):
            return
        if down:
            self.press_button(BUTTONS[button])
        else:
            self.release_button(BUTTONS[button])

    def _op_scroll(self, op):
        dy = integer(op.get("dy"))
        if dy is not None:
            self.scroll_units(vertical=dy)

    def _op_hscroll(self, op):
        dx = integer(op.get("dx"))
        if dx is not None:
            self.scroll_units(horizontal=dx)

    def _op_key(self, op):
        vk = integer(op.get("vk"))
        down = op.get("down")
        code = self.keycodes.get(vk) if vk is not None else None
        if code is None or not isinstance(down, bool):
            return
        if down:
            self.backend.key(code, True)
            self.keys.add(vk)
        elif vk in self.keys:
            self.backend.key(code, False)
            self.keys.discard(vk)

    def _op_text(self, op):
        text = op.get("text")
        if not isinstance(text, str):
            return
        for char in text[:MAX_TEXT]:
            self.type_char(char)

    def _op_touch(self, op):
        finger = integer(op.get("id"))
        event = op.get("event")
        x, y = number(op.get("x")), number(op.get("y"))
        if finger is None or not isinstance(event, str) or x is None or y is None:
            return
        x = min(max(x, 0.0), 1.0) * self.width
        y = min(max(y, 0.0), 1.0) * self.height
        if event == "down":
            self.touch.down(finger, x, y)
        elif event == "move":
            self.touch.move(finger, x, y)
        elif event == "up":
            self.touch.up(finger)
        elif event == "cancel":
            self.touch.cancel()

    def _op_release(self, op):
        self.release_all()

    # --- letting go ---------------------------------------------------------

    def release_all(self) -> None:
        """Every button and key, and any touch gesture: what a device that leaves
        or switches screen must not leave held in an app."""
        self.touch.cancel()
        for button in sorted(self.buttons):
            self.release_button(button)
        for vk in sorted(self.keys):
            # A keycode the keymap has lost since it went down is harmless here.
            self.backend.key(self.keycodes[vk], False)
        self.keys.clear()
        self.scroll_v = self.scroll_h = 0.0
        self.hide_cursor()


class Touch:
    """Fingers on the screen as a click, a drag or a scroll.

    One finger: the pointer goes where it lands and nothing is pressed. If it
    moves more than SLOP of the diagonal the button goes down at the landing
    point and the pointer follows (a drag). If it lifts first, that point is a
    click. A second finger makes the gesture a scroll: two fingers' average
    movement turns into wheel notches, natural direction (fingers up scroll
    down), and a button already down goes up first. So a scroll never starts
    with a click in the app.
    """

    def __init__(self, owner):
        self.owner = owner
        self.fingers = {}
        self.primary = None
        self.start = (0.0, 0.0)
        self.anchor = (0.0, 0.0)
        self.pressed = False
        self.scrolling = False

    def _diagonal(self):
        return math.hypot(self.owner.width, self.owner.height)

    def _average(self):
        count = len(self.fingers)
        x = sum(position[0] for position in self.fingers.values()) / count
        y = sum(position[1] for position in self.fingers.values()) / count
        return (x, y)

    def down(self, finger, x, y):
        if finger in self.fingers:
            return self.move(finger, x, y)
        self.fingers[finger] = (x, y)
        if self.primary is None:
            self.primary = finger
            self.start = (x, y)
            self.owner.move_abs(x, y)
            return
        # Second finger: a scroll, never a click, and whatever the first finger
        # already pressed is let go first.
        if self.pressed:
            self.owner.release_button(1)
            self.pressed = False
        if not self.scrolling:
            self.scrolling = True
            self.anchor = self._average()
        else:
            self.anchor = self._average()  # a third finger must not jump the average

    def move(self, finger, x, y):
        if finger not in self.fingers:
            return
        self.fingers[finger] = (x, y)
        if self.scrolling:
            return self._scroll()
        if finger != self.primary:
            return
        if self.pressed:
            self.owner.move_abs(x, y)
            return
        if math.hypot(x - self.start[0], y - self.start[1]) < SLOP * self._diagonal():
            return
        self.owner.move_abs(*self.start)
        self.owner.press_button(1)
        self.pressed = True
        self.owner.move_abs(x, y)

    def up(self, finger):
        if finger not in self.fingers:
            return
        del self.fingers[finger]
        if self.scrolling:
            if self.fingers:
                # The average jumps when a finger leaves; that jump is not a
                # scroll, so the anchor starts again from the fingers left.
                self.anchor = self._average()
            else:
                self._end()
            return
        if finger != self.primary:
            return
        if self.pressed:
            self.owner.release_button(1)
            self.pressed = False
        else:
            self.owner.move_abs(*self.start)
            self.owner.press_button(1)
            self.owner.release_button(1)  # a tap is a click at the landing point
        self.primary = None
        if self.fingers:
            # The remaining fingers are a scroll now, not a second click.
            self.scrolling = True
            self.anchor = self._average()
        else:
            self._end()

    def cancel(self):
        """No click: whatever is held goes up, and the gesture ends."""
        if self.pressed:
            self.owner.release_button(1)
        self._end()

    def _end(self):
        self.fingers.clear()
        self.primary = None
        self.pressed = False
        self.scrolling = False

    def _scroll(self):
        average = self._average()
        dx = average[0] - self.anchor[0]
        dy = average[1] - self.anchor[1]
        self.anchor = average
        if not dx and not dy:
            return
        # Fingers up (y down) push the content up, which is Moonlight's scroll
        # down (a notch up is +120), so the movement's sign is the wheel's.
        self.owner.scroll_units(vertical=dy / (SCROLL_STEP * self.owner.height) * NOTCH,
                                horizontal=dx / (SCROLL_STEP * self.owner.width) * NOTCH)


class GtkCursor:
    """The pointer Gamescope does not draw, as a click-through overlay window.

    The recipe is the toast's (ADR 0019): a full-screen RGBA window tagged
    STEAM_OVERLAY=1 after realize, so Gamescope draws it over the app and leaves
    focus alone. Its input shape is empty, so a click at the arrow reaches the
    app under it. Mapped only while it shows, and unmapped after a few idle
    seconds, because Gamescope has one overlay slot.
    """

    def __init__(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk
        self.GLib = GLib
        self.Gtk = Gtk
        window = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        window.set_title("couchdogs-input")
        window.set_decorated(False)
        window.set_accept_focus(False)
        window.set_skip_taskbar_hint(True)
        visual = window.get_screen().get_rgba_visual()
        if visual is not None:
            window.set_visual(visual)
        window.set_app_paintable(True)
        window.fullscreen()
        window.connect("draw", self._draw)
        window.connect("realize", self._realize)
        self.window = window
        self.at = (0.0, 0.0)
        self.shown = False
        self.timer = 0

    def _realize(self, window):
        import cairo
        import subprocess
        # No input at all: clicks reach the app and focus never moves here.
        window.input_shape_combine_region(cairo.Region())
        xid = window.get_window().get_xid()
        subprocess.run(["xprop", "-id", str(xid), "-f", "STEAM_OVERLAY", "32c",
                        "-set", "STEAM_OVERLAY", "1"], check=False)

    def _draw(self, widget, cr):
        import cairo
        cr.set_operator(cairo.OPERATOR_CLEAR)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        x, y = self.at
        # A small arrow with a dark outline, legible on any app.
        points = ((0, 0), (0, 18), (4.5, 14), (7.5, 20.5), (10, 19.5), (7, 13), (12.5, 12.5))
        for close, colour, width in ((True, (0.1, 0.1, 0.11), 3.0), (True, (0.98, 0.96, 0.93), 1.4)):
            cr.set_line_width(width)
            cr.move_to(x + points[0][0], y + points[0][1])
            for px, py in points[1:]:
                cr.line_to(x + px, y + py)
            if close:
                cr.close_path()
            cr.set_source_rgb(*colour)
            cr.stroke()
        return False

    def show(self, x, y):
        self.at = (x, y)
        if not self.shown:
            self.window.show_all()
            self.shown = True
        self.window.queue_draw()
        self._stop_timer()
        self.timer = self.GLib.timeout_add(CURSOR_HIDE_MS, self._timeout)

    def hide(self):
        self._stop_timer()
        if self.shown:
            self.window.hide()
            self.shown = False

    def _stop_timer(self):
        if self.timer:
            self.GLib.source_remove(self.timer)
            self.timer = 0

    def _timeout(self):
        self.timer = 0
        self.hide()
        return False


def bind(path: Path) -> socket.socket:
    """The datagram socket the server sends to: 0777, because the server is
    another container (uid 1000) and a stale file would block bind for ever."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(str(path))
    os.chmod(path, 0o777)
    return sock


class Daemon:
    """The socket's side: parse a datagram, hand it to Input, log a kind once."""

    def __init__(self, inp: Input):
        self.input = inp
        self.reported = set()

    def handle(self, datagram: bytes) -> bool:
        try:
            text = datagram.decode("utf-8")
        except UnicodeDecodeError:
            self._once("a datagram that is not UTF-8")
            return False
        try:
            op = json.loads(text)
        except (ValueError, RecursionError):
            self._once("a datagram that is not JSON")
            return False
        if not isinstance(op, dict):
            self._once("a datagram that is not a JSON object")
            return False
        understood = self.input.feed(op)
        if not understood:
            self._once("an unknown op")
        return understood

    def _once(self, kind: str) -> None:
        # One line per kind, never the contents: this is a device's input.
        if kind not in self.reported:
            self.reported.add(kind)
            log(f"ignoring {kind}")

    def serve(self, sock: socket.socket) -> None:
        """Read datagrams on this thread until the process ends."""
        while True:
            try:
                data = sock.recv(MAX_DATAGRAM)
            except OSError:
                continue  # a datagram too long for the buffer is not one of ours
            self.handle(data)

    def watch(self, sock: socket.socket, glib) -> None:
        """The same, driven by GLib's loop (the GTK path), so GTK and the socket
        stay in one process and one thread."""
        sock.setblocking(False)

        def readable(_fd, _condition):
            while True:
                try:
                    data = sock.recv(MAX_DATAGRAM)
                except BlockingIOError:
                    return True
                except OSError:
                    return True
                self.handle(data)

        glib.io_add_watch(sock.fileno(), glib.PRIORITY_DEFAULT, glib.IO_IN, readable)


def run_gtk(sock: socket.socket, daemon: Daemon) -> None:
    """The cursor overlay and the socket together, until the process ends."""
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk
    cursor = GtkCursor()
    daemon.input.cursor = cursor
    daemon.watch(sock, GLib)
    Gtk.main()


def main() -> int:
    # Gamescope's child has its own Xwayland on DISPLAY; GTK must not pick Wayland.
    os.environ.setdefault("DISPLAY", ":0")
    os.environ.setdefault("GDK_BACKEND", "x11")
    path = socket_path()
    try:
        sock = bind(path)
    except OSError as error:
        log(f"cannot bind {path}: {error}")
        return 1
    try:
        backend = XTestBackend()
    except Exception as error:  # noqa: BLE001 - any libX11 failure is the same to us
        log(f"cannot use the X display: {error}")
        return 1
    daemon = Daemon(Input(backend))
    log(f"listening on {path}")
    try:
        run_gtk(sock, daemon)
    except Exception as error:  # noqa: BLE001 - GTK failing costs the cursor, not input
        log(f"no cursor window ({error}), injecting without it")
        sock.setblocking(True)
        daemon.serve(sock)
    return 0


if __name__ == "__main__":
    sys.exit(main())
