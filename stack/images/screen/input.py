#!/usr/bin/python3
"""couchdogs-input: a device's mouse, keyboard and touch into a screen's X apps (ADR 0028).

The server turns Moonlight's input packets into one JSON object per datagram and
sends them to `input.sock` in the runtime dir of the screen the device is
watching (beside that screen's `pipewire-0`):

    {"op":"abs","x":0.5,"y":0.25}                 pointer to a fraction of the screen
    {"op":"rel","dx":-3,"dy":8}                   pointer by pixels
    {"op":"button","button":1,"down":true}        Moonlight's 1..5 (left, middle, right, X1, X2)
    {"op":"scroll","dy":120}                      Moonlight units, 120 = one notch, up is positive
    {"op":"hscroll","dx":-120}
    {"op":"key","vk":65,"down":true}              a Windows virtual-key code
    {"op":"text","text":"hello"}                  up to 32 characters
    {"op":"touch","id":1,"event":"down","x":0.5,"y":0.5}
    {"op":"touch-mode","mode":"scroll"}           one-finger swipes scroll, not drag
    {"op":"release"}                              let go of that device's buttons and keys

Every device's datagram also carries `"dev":"<device id>"` (M1): one screen can have two
devices on it (a handheld and a phone joined to the TV), and each keeps its own
gesture, held keys, held buttons and scroll remainder, so one leaving does not
cancel the other's drag. A datagram without `dev` is the empty device, which is
what a test or an older server sends. `touch-mode` is the screen's, not a
device's: one app is in front of all of them.

Moonlight Android sends no `touch` ops: its native touch passthrough is off, so
a one-finger swipe arrives as `abs` moves with button 1 held. In scroll mode an
absolute pointer's left button therefore stands in for one finger: button 1 down
at the device's last `abs` position is a finger down, `abs` while held is a
finger move, and button 1 up is a finger up (ADR 0051). A device whose most
recent pointer op was `rel` (a laptop mouse, Moonlight's trackpad mode) keeps
its plain buttons.

Events are injected with XTest into the screen's Xwayland, because device
screens run Gamescope's headless backend, which has no libinput: a uinput mouse
or touchscreen never reaches the X apps there. The whole point of touch is
"tap = click" in Plex, Steam, YouTube, ES-DE and the home screen. An app
that runs its own compositor (Steam) gets the pointer on its own display
instead (Router, INPUT_DISPLAY_PROP).

Gamescope draws its own pointer into the capture on both backends, so the
daemon draws none (an earlier overlay arrow showed as a second cursor); the
screen hides Gamescope's after 3 s still (entry.sh's -C).

The X backend and the socket are two places with their own rules. One
reader thread only copies datagrams out of the socket into a bounded queue (the
kernel refuses a send when ten datagrams wait, and a dropped button-up is a
button held in the app); one worker thread does everything that touches X,
because an X connection belongs to one thread.

The touch state machine and the key map are separate from the socket and from
X, so the tests run them with a fake keyboard and no display.

Never logged: keys, text, coordinates. A bad datagram logs one line per kind.
"""
import collections
import json
import math
import os
import queue
import re
import socket
import sys
import threading
import time
import unicodedata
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
# In scroll mode a finger held still this long before it moves starts a drag
# instead of a scroll, so a slider (a player's seek bar) can be grabbed.
HOLD_S = 0.4
# A swipe in scroll mode keeps scrolling after the finger lifts, slowing down
# like a phone's list. While a hold or a glide is due the worker waits this
# short step, so both happen on time instead of at the next half-second tick.
GLIDE_STEP_S = 0.02
# A glide lasts at most this long after the lift.
GLIDE_MAX_S = 1.0
# The glide's speed halves every this long.
GLIDE_HALF_LIFE_S = 0.25
# A glide starts only above, and stops below, this many notches per second.
GLIDE_MIN = 2
# The finger's speed comes from its moves within this long before the lift; a
# finger that rested longer than this does not glide.
GLIDE_WINDOW_S = 0.1
# Moves can arrive bunched (Wi-Fi aggregation, or the worker briefly busy), so the
# span between the samples the worker processed can be far shorter than the finger
# actually took. No touchscreen reports faster than 60 Hz, so a shorter span is
# treated as one frame: otherwise a near-zero span makes the speed, and the glide,
# run away.
GLIDE_MIN_SPAN_S = 1 / 60
# A glide's release speed is capped at this many notches per second. A fast real
# flick reaches about this, and with GLIDE_HALF_LIFE_S it sends a page or two of
# notches over the glide, so a bunched burst cannot fling the list to the bottom.
GLIDE_MAX_SPEED = 80
# How long a spare keycode keeps its keysym after the last text: clients fetch the
# keymap asynchronously, so reverting in the same burst as the press lost the
# character (I2).
SPARE_HOLD_S = 2.0
# How many keycodes the spare path rotates through. Only keycodes that held
# NoSymbol when the daemon started are ever used.
SPARE_KEYCODES = 8
# A slot a burst comes back to waits this long after its last press before its
# keysym is rewritten: clients resolve the press from the keymap they fetch later
# (I2), so a keycode must not change under a press that just happened. Eight slots
# make this rare; the wait is xdotool's own answer to the same race.
SPARE_REMAP_HOLD_S = 0.08
# Chromium (every TV app: YouTube, Plex, Steam's CEF) types nothing for a spare
# keycode: it sends a keydown for "í" and never inserts it. It does compose a dead
# key followed by a letter, so an accented Latin letter is typed that way: the
# combining mark's dead keysym, then the base letter's own key. Each dead key has
# a keycode of its own at level 0 (Shift with a dead key did not compose), mapped
# once at start so no app holds a keymap from before it.
DEAD_KEYSYMS = {
    "̀": 0xFE50,  # dead_grave
    "́": 0xFE51,  # dead_acute
    "̂": 0xFE52,  # dead_circumflex
    "̃": 0xFE53,  # dead_tilde
    "̈": 0xFE57,  # dead_diaeresis
    "̧": 0xFE5B,  # dead_cedilla
}
# How often the worker wakes with no datagram, to revert a spare keycode.
WORKER_TICK_S = 0.5
# How often the root size is re-read, so a TV mode change does not scale every
# coordinate to the old size (M7).
SIZE_CHECK_S = 1.0
# How often the worker checks that the dead keys are still mapped. Xwayland
# loads a new keymap after the daemon starts (seen on the TV), which wipes them;
# mapping one again only at the press lost that accent, since clients fetch the
# new keymap after the key has gone by.
DEAD_CHECK_S = 1.0
# How many datagrams may wait for the worker. A stalled worker (Xwayland or
# Gamescope hung) must not queue minutes of stale input into a capped container.
QUEUE_LIMIT = 512
# The ops a full queue may drop: a move says where the finger or pointer was, and
# a stale one is worse than none. Everything else (button, key, text, touch,
# release) is state, and dropping it leaves it held in the app.
MOVE_OPS = frozenset({"rel", "abs", "scroll", "hscroll"})
# The one finger an absolute pointer's left button stands in for in scroll mode.
# A string, so it cannot be confused with a touchscreen's integer pointer id.
POINTER_FINGER = "pointer"

# An app with its own compositor inside (Steam's nested Gamescope, ADR 0021)
# names that compositor's X display in this property on its window here. The
# nested Gamescope reads its pointer from SDL, which goes relative while Steam
# hides its cursor and then ignores every absolute move: a touch never reached
# Steam. Into its own display the same XTest events land where they should.
INPUT_DISPLAY_PROP = "COUCHDOGS_INPUT_DISPLAY"
DISPLAY_NAME = re.compile(r":[0-9]{1,4}")
# How often the window in front is asked for that property. A touch's down,
# moves and up come within this, so one gesture keeps one display.
FOCUS_CHECK_S = 0.25
# Apps run as this uid, and the app's Xwayland lets in only its own user, as the
# screen's does (entry.sh's xhost): the daemon opens an app's display as it.
APP_UID = 1000

# Moonlight's button numbers are 1 to 5; X's are 1, 2, 3 then 8 and 9 (X1, X2).
BUTTONS = {1: 1, 2: 2, 3: 3, 4: 8, 5: 9}

# Windows virtual-key codes to X keysym names. Letters and digits are ranges
# built below; everything else Moonlight's keyboard can send is named here.
VK_KEYSYMS = {
    0x08: "BackSpace", 0x09: "Tab", 0x0D: "Return", 0x10: "Shift_L", 0x11: "Control_L",
    0x12: "Alt_L", 0x13: "Pause", 0x14: "Caps_Lock", 0x1B: "Escape", 0x20: "space",
    0x21: "Prior", 0x22: "Next", 0x23: "End", 0x24: "Home", 0x25: "Left", 0x26: "Up",
    0x27: "Right", 0x28: "Down", 0x2C: "Print", 0x2D: "Insert", 0x2E: "Delete",
    0x0C: "Clear", 0xE2: "less",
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
# VK_F13..VK_F24 (0x7C..0x87): a hardware keyboard on the handheld sends them.
VK_KEYSYMS.update({0x7C + index: f"F{index + 13}" for index in range(12)})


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


def dead_key_parts(char: str):
    """(combining mark, base letter) for a letter a dead key composes, such as
    "ã" -> ("\\u0303", "a"), or None. Only an ASCII letter with one of the marks
    in DEAD_KEYSYMS: those are the keys the keyboard has and the dead keys mapped."""
    parts = unicodedata.normalize("NFD", char)
    if len(parts) == 2 and parts[0].isascii() and parts[0].isalpha() and parts[1] in DEAD_KEYSYMS:
        return parts[1], parts[0]
    return None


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


def op_kind(datagram: bytes) -> str:
    """The op name a datagram claims, without parsing it as JSON: the reader needs
    this to know what a full queue may drop, and the socket is the one place that
    must only copy bytes. The server writes `"op"` first, and anything this cannot
    read counts as state, which is never dropped."""
    key = datagram.find(b'"op"')
    if key < 0:
        return ""
    colon = datagram.find(b":", key + 4)
    if colon < 0:
        return ""
    quote = datagram.find(b'"', colon + 1)
    if quote < 0:
        return ""
    end = datagram.find(b'"', quote + 1)
    if end < 0:
        return ""
    return datagram[quote + 1:end].decode("ascii", "replace")


def droppable(datagram: bytes) -> bool:
    """Whether a full queue may lose this datagram: a pointer or wheel move, or a
    finger moving. A finger's move carries its whole position, so the next one
    (or its up) puts it right; a finger going down or up is state. The server
    writes touch ops with boost::json, which has no spaces, hence the fixed form."""
    kind = op_kind(datagram)
    if kind in MOVE_OPS:
        return True
    return kind == "touch" and b'"event":"move"' in datagram


class XTestBackend:
    """XTest and the keyboard map, through Xlib, on `name` (DISPLAY by default),
    opened as `uid` when given."""

    def __init__(self, name=None, uid=None):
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
        x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XGetGeometry.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                     ctypes.POINTER(ctypes.c_ulong),
                                     ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
                                     ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
                                     ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
        x11.XGetGeometry.restype = ctypes.c_int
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
        x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        x11.XInternAtom.restype = ctypes.c_ulong
        x11.XGetWindowProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long, ctypes.c_long,
            ctypes.c_int, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_void_p)]
        x11.XGetWindowProperty.restype = ctypes.c_int
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        install_error_handler(x11)
        self.name = name or os.environ.get("DISPLAY", ":0")
        self.atoms = {}
        self.alive = True
        if uid is None:
            self.display = x11.XOpenDisplay(self.name.encode())
        else:
            # The server checks the connecting process's uid (SO_PEERCRED),
            # taken at connect, so only the connect needs it.
            euid = os.geteuid()
            os.seteuid(uid)
            try:
                self.display = x11.XOpenDisplay(self.name.encode())
            finally:
                os.seteuid(euid)
        if not self.display:
            raise RuntimeError(f"cannot open the X display {self.name}")
        self.screen = x11.XDefaultScreen(self.display)
        self.root = x11.XDefaultRootWindow(self.display)
        # An app's display goes away with the app. Xlib's default then exits the
        # process; this marks the connection dead instead (libX11 1.7+).
        self._on_exit = None
        if uid is not None and hasattr(x11, "XSetIOErrorExitHandler"):
            handler_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)
            self._on_exit = handler_type(lambda _display, _data: self._lost())
            x11.XSetIOErrorExitHandler.argtypes = [ctypes.c_void_p, handler_type, ctypes.c_void_p]
            x11.XSetIOErrorExitHandler(self.display, self._on_exit, None)

    def _lost(self) -> None:
        self.alive = False

    def close(self) -> None:
        """Safe on a connection Xlib already found dead: it then skips the server."""
        self.x11.XCloseDisplay(self.display)

    def _atom(self, name: str) -> int:
        if name not in self.atoms:
            self.atoms[name] = int(self.x11.XInternAtom(self.display, name.encode(), 0))
        return self.atoms[name]

    def _property(self, window: int, name: str, length: int):
        """A window property: a list for 32-bit ones, bytes for strings, None if
        the window or the property is not there."""
        ctypes = self.ctypes
        kind, fmt = ctypes.c_ulong(), ctypes.c_int()
        count, after, data = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p()
        status = self.x11.XGetWindowProperty(
            self.display, window, self._atom(name), 0, length, 0, 0,  # AnyPropertyType
            ctypes.byref(kind), ctypes.byref(fmt), ctypes.byref(count),
            ctypes.byref(after), ctypes.byref(data))
        if status != 0 or not data.value:
            return None
        try:
            if fmt.value == 32:  # Xlib hands 32-bit items over as longs
                items = ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))
                return [int(items[index]) for index in range(count.value)]
            if fmt.value == 8:
                return ctypes.string_at(data, count.value)
            return None
        finally:
            self.x11.XFree(data)

    def focused_input_display(self):
        """The display the app in front names in INPUT_DISPLAY_PROP, or None."""
        focused = self._property(self.root, "GAMESCOPE_FOCUSED_WINDOW", 1)
        if not isinstance(focused, list) or not focused or not focused[0]:
            return None
        value = self._property(focused[0], INPUT_DISPLAY_PROP, 16)
        if not isinstance(value, bytes):
            return None
        return value.decode("ascii", "replace").strip("\0 ")

    def screen_size(self):
        """The root's size as X reports it now. XDisplayWidth is a macro over the
        Screen this connection filled at XOpenDisplay, and this connection never
        reads the event that would refresh it, so a mode change was invisible (m1).
        One round trip, once a second, is what refresh_size() asks for."""
        root = self.ctypes.c_ulong()
        x, y = self.ctypes.c_int(), self.ctypes.c_int()
        width, height = self.ctypes.c_uint(), self.ctypes.c_uint()
        border, depth = self.ctypes.c_uint(), self.ctypes.c_uint()
        found = self.x11.XGetGeometry(
            self.display, self.root, self.ctypes.byref(root), self.ctypes.byref(x),
            self.ctypes.byref(y), self.ctypes.byref(width), self.ctypes.byref(height),
            self.ctypes.byref(border), self.ctypes.byref(depth))
        if not found:
            return (self.x11.XDisplayWidth(self.display, self.screen),
                    self.x11.XDisplayHeight(self.display, self.screen))
        return (int(width.value), int(height.value))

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

    def spare_keycodes(self, count: int):
        """Up to `count` keycodes with no keysym at all, for typing a character
        the keyboard does not have (xdotool's way). From the top down, because
        layouts leave the far end of the range empty."""
        low, high = self.keycode_range()
        free = []
        for keycode in range(high, low - 1, -1):
            if not any(self.levels(keycode)):
                free.append(keycode)
                if len(free) == count:
                    break
        return free

    def remap(self, keycode: int, keysyms) -> None:
        values = (self.ctypes.c_ulong * len(keysyms))(*keysyms)
        self.x11.XChangeKeyboardMapping(self.display, keycode, len(keysyms), values, 1)
        self.x11.XSync(self.display, 0)


_error_handlers = None


def install_error_handler(x11) -> None:
    """A failed request (a window that closed between two calls) is an answer,
    not the end: Xlib's default error handler exits the process. A lost
    connection goes to the display's exit handler, which still exits for the
    screen's display and only marks an app's display dead; Xlib's default I/O
    handler would exit before either runs."""
    global _error_handlers
    if _error_handlers is not None:
        return
    import ctypes
    error_type = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    io_type = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)

    def lost(_display):
        log("an X display went away")
        return 0

    _error_handlers = (error_type(lambda _display, _event: 0), io_type(lost))
    x11.XSetErrorHandler.argtypes = [error_type]
    x11.XSetErrorHandler(_error_handlers[0])
    x11.XSetIOErrorHandler.argtypes = [io_type]
    x11.XSetIOErrorHandler(_error_handlers[1])


def fit(x: int, y: int, outer, inner):
    """A pixel on the screen to the one under it on an app's own display, which
    Gamescope fits into the screen, centred (letterboxed when the shapes differ)."""
    (outer_w, outer_h), (inner_w, inner_h) = outer, inner
    scale = min(outer_w / inner_w, outer_h / inner_h)
    nx = (x - (outer_w - inner_w * scale) / 2) / scale
    ny = (y - (outer_h - inner_h * scale) / 2) / scale
    return (min(max(round(nx), 0), inner_w - 1), min(max(round(ny), 0), inner_h - 1))


class Router:
    """The screen's backend, with the pointer sent into the app in front when that
    app names its own display (INPUT_DISPLAY_PROP; Steam's nested Gamescope).

    Keys stay on the screen's display: SDL passes them through to the nested
    Gamescope as they are, and the spare keycodes are remapped there. A button
    is let go on the display it went down on, so a drag that outlives a focus
    change does not leave a button held. `opener(name)` opens an app's display.
    """

    def __init__(self, screen, opener, clock=None):
        self.screen = screen
        self.opener = opener
        self.clock = clock or time.monotonic
        self.checked = -math.inf
        self.target = None  # the app display's backend, or None for the screen
        self.sizes = None  # (screen size, app display size) at the last check
        self.inner = {}  # display name -> its backend
        self.failed = set()  # names that would not open, logged once each
        self.pressed = {}  # X button -> the backend it went down on

    def __getattr__(self, name):
        return getattr(self.screen, name)

    def _pointer_target(self):
        now = self.clock()
        if now - self.checked < FOCUS_CHECK_S:
            return self.target
        self.checked = now
        for name, backend in list(self.inner.items()):
            if not backend.alive:
                del self.inner[name]
                backend.close()
        name = self.screen.focused_input_display()
        target = None
        if name and DISPLAY_NAME.fullmatch(name) and name != self.screen.name:
            target = self.inner.get(name)
            if target is None:
                try:
                    target = self.opener(name)
                except Exception as error:  # noqa: BLE001 - any libX11 failure is the same
                    if name not in self.failed:
                        self.failed.add(name)
                        log(f"cannot open the app's display {name}: {error}")
                    target = None
                else:
                    self.inner[name] = target
                    self.failed.discard(name)
        if target is not self.target:
            log(f"pointer into the app's own display {name}" if target is not None
                else "pointer on the screen's display")
            self.target = target
        if target is not None:
            self.sizes = (self.screen.screen_size(), target.screen_size())
        return target

    def move_abs(self, x: int, y: int) -> None:
        target = self._pointer_target()
        if target is None:
            self.screen.move_abs(x, y)
        else:
            target.move_abs(*fit(x, y, *self.sizes))

    def move_rel(self, dx: int, dy: int) -> None:
        (self._pointer_target() or self.screen).move_rel(dx, dy)

    def button(self, xbutton: int, down: bool) -> None:
        if down:
            backend = self._pointer_target() or self.screen
            self.pressed[xbutton] = backend
        else:
            backend = self.pressed.pop(xbutton, None) or self._pointer_target() or self.screen
        backend.button(xbutton, down)


class Input:
    """The screen's pointer and keyboard: what a datagram does, without X.

    `backend` is XTestBackend, or a fake with the same methods in the tests.
    Coordinates in datagrams
    are fractions of the screen; the backend gets pixels. `clock` is
    time.monotonic and `sleep` is time.sleep unless a test wants to move time.

    The pointer is the screen's one pointer, so its position is here. Everything
    that is a device's own is per dev: buttons, held keys, scroll remainders and
    the touch gesture (M1). Two devices on one screen (a handheld and a phone
    joined to the TV) must not share a gesture, and one leaving must not let go of
    the other's drag. The touch mode is the screen's too: one app is in front of
    every device, and a gesture keeps the mode it started with.
    """

    def __init__(self, backend, clock=None, sleep=None):
        self.backend = backend
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep
        self.touch_mode = "drag"
        self.width, self.height = backend.screen_size()
        self.size_checked = -math.inf
        self.pointer = (self.width / 2.0, self.height / 2.0)
        self.buttons = set()  # X button numbers really down (one pointer)
        self.devices = {}
        self.keycodes = {}
        for vk, name in VK_KEYSYMS.items():
            code = backend.keycode_for(backend.keysym(name))
            if code:
                # Resolved once: the only remapping this daemon does is on a free
                # keycode (spare or dead), so a key's own keycode never changes.
                self.keycodes[vk] = code
        self.shift_keycode = backend.keycode_for(backend.keysym("Shift_L"))
        # Either side: a hardware keyboard on the handheld holds Shift_R as readily
        # as Shift_L, and a held Shift upper-cases typed text (m3).
        self.shift_keycodes = [code for code in (
            self.shift_keycode, backend.keycode_for(backend.keysym("Shift_R"))) if code]
        # Typing a character this keyboard does not have remaps a keycode that
        # holds nothing. The mapping stays in place, because clients fetch the
        # keymap asynchronously and reverting at once lost the character (I2);
        # it is reverted after SPARE_HOLD_S without text, and the slots are chosen
        # so a mapping is never rewritten just after a press on it.
        free = list(backend.spare_keycodes(SPARE_KEYCODES + len(DEAD_KEYSYMS)))
        self.spare_pool = free[:SPARE_KEYCODES]
        self.spare_mapped = {}  # keycode -> keysym now mapped there
        self.spare_pressed = {}  # keycode -> clock time of the last press there
        self.spare_deadline = None
        # The dead keys take the free keycodes below the spare pool, and keep
        # them: a dead keysym on a key nobody presses changes nothing else.
        self.dead_keycodes = {}  # combining mark -> its dead key's keycode
        for (mark, keysym), keycode in zip(DEAD_KEYSYMS.items(), free[SPARE_KEYCODES:]):
            backend.remap(keycode, (keysym,))
            self.dead_keycodes[mark] = keycode
        self.dead_checked = self.clock()

    # --- per-device state ---------------------------------------------------

    def device(self, name):
        """The state for one datagram's `dev`; no `dev` is the empty device."""
        if not isinstance(name, str):
            name = ""
        state = self.devices.get(name)
        if state is None:
            state = self.devices[name] = Device(self, name)
        return state

    # --- the screen's one pointer -------------------------------------------

    def refresh_size(self) -> None:
        """Re-read the root size, at most once a second: a TV mode change would
        otherwise scale every coordinate to the old size (M7)."""
        now = self.clock()
        if now - self.size_checked < SIZE_CHECK_S:
            return
        self.size_checked = now
        size = self.backend.screen_size()
        if size == (self.width, self.height):
            return
        self.width, self.height = size
        self.pointer = (min(max(self.pointer[0], 0.0), self.width - 1.0),
                        min(max(self.pointer[1], 0.0), self.height - 1.0))

    def move_abs(self, x: float, y: float) -> None:
        x = min(max(x, 0.0), self.width - 1.0)
        y = min(max(y, 0.0), self.height - 1.0)
        self.pointer = (x, y)
        self.backend.move_abs(round(x), round(y))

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

    # --- text and the spare keycodes ----------------------------------------

    def type_char(self, device, char: str) -> None:
        own = self.own_key(char)
        if own is None:
            dead = self.dead_key_for(char)
            if dead is not None:
                self.type_dead(device, dead, *self.own_key(dead_key_parts(char)[1]))
                return
            # No key types it, or it sits on a level this keyboard reaches only
            # with a group switch (M4): a spare keycode says the character itself.
            self.type_with_spare(device, keysym_for(char))
            return
        held = self.lift_shifts(device)
        self.press_own(*own)
        self.restore_shifts(held)

    def own_key(self, char: str):
        """(keycode, shift) for a character on this keyboard's first two levels,
        or None: odd levels need shift ("a" is level 0, "A" level 1)."""
        keysym = keysym_for(char)
        code = self.backend.keycode_for(keysym)
        levels = self.backend.levels(code) if code else ()
        if not code or keysym not in levels or levels.index(keysym) >= 2:
            return None
        return code, levels.index(keysym) % 2 == 1 and bool(self.shift_keycode)

    def press_own(self, code: int, shift: bool) -> None:
        if shift:
            self.backend.key(self.shift_keycode, True)
        self.backend.key(code, True)
        self.backend.key(code, False)
        if shift:
            self.backend.key(self.shift_keycode, False)

    def dead_key_for(self, char: str):
        """The keycode of the dead key that composes `char` with its base
        letter, or None (no such mark, no keycode for it, or no key for the
        letter). A keycode the keymap has since given something else is left
        alone: then the spare path types the character."""
        parts = dead_key_parts(char)
        if parts is None or self.own_key(parts[1]) is None:
            return None
        code = self.dead_keycodes.get(parts[0])
        if code is None:
            return None
        return code if self.ensure_dead_key(parts[0], code) else None

    def ensure_dead_key(self, mark: str, code: int) -> bool:
        """Whether `code` holds the dead key for `mark`, mapping it again when a
        new keymap left the keycode empty. A keycode the keymap has since given
        something else is left alone."""
        keysym = DEAD_KEYSYMS[mark]
        levels = self.backend.levels(code)
        if levels[:1] == (keysym,):
            return True
        if any(levels):
            return False
        self.backend.remap(code, (keysym,))
        return True

    def type_dead(self, device, dead: int, code: int, shift: bool) -> None:
        # The dead key goes without Shift (Shift with it did not compose); the
        # capital comes from Shift on the letter, as on a real keyboard.
        held = self.lift_shifts(device)
        self.backend.key(dead, True)
        self.backend.key(dead, False)
        self.press_own(code, shift)
        self.restore_shifts(held)

    def lift_shifts(self, device):
        """Every Shift this device holds goes up, and is returned to be pressed
        again after the character: a held one upper-cases a lower-case character,
        and a spare keycode mapped to a cased letter would give its capital (M4,
        m3)."""
        held = [code for code in self.shift_keycodes
                if any(self.keycodes.get(vk) == code for vk in device.keys)]
        for code in held:
            self.backend.key(code, False)
        return held

    def restore_shifts(self, held) -> None:
        for code in held:
            self.backend.key(code, True)

    def type_with_spare(self, device, keysym: int) -> None:
        """Type a keysym on a keycode the keyboard does not use, and leave the
        mapping there until the text has been away for SPARE_HOLD_S."""
        if not self.spare_pool:
            return
        # A slot that already holds the keysym needs no mapping and no wait, which
        # is what repeated characters and a burst of a few characters cost.
        keycode = next((code for code, mapped in self.spare_mapped.items() if mapped == keysym),
                       None)
        if keycode is None:
            # Otherwise the slot pressed longest ago, so a long burst spreads over
            # the pool instead of rewriting the slot it pressed a moment ago: the
            # press resolves from the keymap a client fetches later (I-B).
            keycode = min(self.spare_pool,
                          key=lambda code: self.spare_pressed.get(code, -math.inf))
            last = self.spare_pressed.get(keycode)
            if last is not None:
                wait = SPARE_REMAP_HOLD_S - (self.clock() - last)
                if wait > 0:
                    # The worker thread is the only one that gets here, so waiting
                    # costs the datagrams already queued, not the socket (I1).
                    self.sleep(wait)
            if self.spare_mapped.get(keycode) != keysym:
                self.backend.remap(keycode, (keysym,))
                self.spare_mapped[keycode] = keysym
        held = self.lift_shifts(device)
        self.backend.key(keycode, True)
        self.backend.key(keycode, False)
        self.restore_shifts(held)
        self.spare_pressed[keycode] = self.clock()
        self.spare_deadline = self.clock() + SPARE_HOLD_S

    def wait_s(self) -> float:
        """How long the worker may wait for a datagram: a short step while a hold
        or a glide is due on any device, so both happen on time instead of at the
        next WORKER_TICK_S. The design keeps these timers on the worker, not on a
        thread of their own, so XTest stays on one connection."""
        for device in self.devices.values():
            if device.touch.busy():
                return GLIDE_STEP_S
        return WORKER_TICK_S

    def tick(self) -> None:
        """Work that is due with no datagram: the spare mappings go back after
        SPARE_HOLD_S without text, never in the same burst as the press, and a
        dead key a new keymap dropped is mapped again before anyone types. A
        finger held still in scroll mode starts its drag here, on time, and a
        running glide sends its next notches."""
        now = self.clock()
        if self.spare_deadline is not None and now >= self.spare_deadline:
            self.clear_spares()
        if now - self.dead_checked >= DEAD_CHECK_S:
            self.dead_checked = now
            for mark, code in self.dead_keycodes.items():
                self.ensure_dead_key(mark, code)
        for device in list(self.devices.values()):
            device.touch.tick(now)

    def clear_spares(self) -> None:
        self.spare_deadline = None
        for keycode in sorted(self.spare_mapped):
            self.backend.remap(keycode, (0,))
        self.spare_mapped.clear()

    # --- datagrams ----------------------------------------------------------

    def feed(self, op: dict) -> bool:
        """One datagram as a JSON object: True when it was understood."""
        self.tick()
        name = op.get("op")
        # A handler name cannot hold a hyphen, so touch-mode maps to _op_touch_mode.
        handler = None
        if isinstance(name, str):
            handler = getattr(self, "_op_" + name.replace("-", "_"), None)
        if handler is None:
            return False
        handler(op)
        return True

    def _op_abs(self, op):
        x, y = number(op.get("x")), number(op.get("y"))
        if x is None or y is None:
            return
        device = self.device(op.get("dev"))
        # Remembered per device: two devices share the one X pointer, but a
        # pointer-finger must land where its own device's last abs was.
        device.pointer_absolute = True
        self.refresh_size()
        x = min(max(x, 0.0), 1.0) * self.width
        y = min(max(y, 0.0), 1.0) * self.height
        device.pointer_at = (x, y)
        if device.pointer_finger:
            # While the button is held it is a finger, so this moves the finger
            # (which scrolls, drags or glides) instead of the plain pointer.
            device.touch.move(POINTER_FINGER, x, y)
        else:
            self.move_abs(x, y)

    def _op_rel(self, op):
        dx, dy = integer(op.get("dx")), integer(op.get("dy"))
        if dx is None or dy is None:
            return
        # A relative pointer is a real mouse or Moonlight's trackpad mode: its
        # button stays a button, even in scroll mode (ADR 0051).
        device = self.device(op.get("dev"))
        device.pointer_absolute = False
        self.backend.move_rel(dx, dy)
        x = min(max(self.pointer[0] + dx, 0.0), self.width - 1.0)
        y = min(max(self.pointer[1] + dy, 0.0), self.height - 1.0)
        self.pointer = (x, y)
        device.pointer_at = (x, y)

    def _op_button(self, op):
        device = self.device(op.get("dev"))
        button = integer(op.get("button"))
        down = op.get("down")
        if button not in BUTTONS or not isinstance(down, bool):
            return
        # A pointer-finger ends even if the mode changed under it: its gesture
        # keeps the mode it started in.
        if button == 1 and device.pointer_finger:
            if down:
                return  # a duplicate press is not a second finger
            device.pointer_finger = False
            device.touch.up(POINTER_FINGER)
            return
        if button == 1 and down and self.touch_mode == "scroll" and device.pointer_absolute:
            # The press waits for the gesture to decide: a swipe must scroll with
            # no button held, and a tap still clicks where the finger landed.
            device.pointer_finger = True
            for other in self.devices.values():
                other.touch.stop_glide()
            device.touch.down(POINTER_FINGER, *device.pointer_at)
            return
        if down:
            device.press_button(BUTTONS[button])
        else:
            device.release_button(BUTTONS[button])

    def _op_scroll(self, op):
        dy = integer(op.get("dy"))
        if dy is not None:
            self.device(op.get("dev")).scroll_units(vertical=dy)

    def _op_hscroll(self, op):
        dx = integer(op.get("dx"))
        if dx is not None:
            self.device(op.get("dev")).scroll_units(horizontal=dx)

    def _op_key(self, op):
        device = self.device(op.get("dev"))
        vk = integer(op.get("vk"))
        down = op.get("down")
        code = self.keycodes.get(vk) if vk is not None else None
        if code is None or not isinstance(down, bool):
            return
        if down:
            self.backend.key(code, True)
            device.keys.add(vk)
        elif vk in device.keys:
            self.backend.key(code, False)
            device.keys.discard(vk)

    def _op_text(self, op):
        text = op.get("text")
        if not isinstance(text, str):
            return
        device = self.device(op.get("dev"))
        for char in text[:MAX_TEXT]:
            self.type_char(device, char)

    def _op_touch_mode(self, op):
        # Anything but the two modes is ignored, so a newer runner cannot put the
        # daemon into a gesture it does not know.
        mode = op.get("mode")
        if mode in ("scroll", "drag") and mode != self.touch_mode:
            # A real change ends every device's glide; the runner repeats the mode
            # on every reconcile pass, so the same mode again must not stop one.
            self.touch_mode = mode
            for device in self.devices.values():
                device.touch.stop_glide()

    def _op_touch(self, op):
        device = self.device(op.get("dev"))
        finger = integer(op.get("id"))
        event = op.get("event")
        x, y = number(op.get("x")), number(op.get("y"))
        if finger is None or not isinstance(event, str) or x is None or y is None:
            return
        self.refresh_size()
        x = min(max(x, 0.0), 1.0) * self.width
        y = min(max(y, 0.0), 1.0) * self.height
        if event == "down":
            # The design says "as soon as any finger lands": a finger on one device
            # stops every device's glide on this screen, so a glide cannot keep
            # sending notches into another device's tap or a slider it holds.
            for other in self.devices.values():
                other.touch.stop_glide()
            device.touch.down(finger, x, y)
        elif event == "move":
            device.touch.move(finger, x, y)
        elif event == "up":
            device.touch.up(finger)
        elif event == "cancel":
            device.touch.cancel()

    def _op_release(self, op):
        self.device(op.get("dev")).release()


class Device:
    """One device's buttons, held keys, scroll remainders and touch gesture.

    The X pointer and the X buttons are the screen's, so this forwards to Input;
    what it keeps is what this device is holding, which is what a release for it
    may let go of.
    """

    def __init__(self, owner, name):
        self.owner = owner
        self.name = name
        self.buttons = set()  # X button numbers this device pressed
        self.keys = set()  # virtual-key codes this device holds
        self.scroll_v = 0.0  # Moonlight scroll units held back
        self.scroll_h = 0.0
        self.touch = Touch(self)
        # Whether the most recent pointer op was abs, and where it put the
        # pointer: in scroll mode button 1 then stands in for a finger there.
        self.pointer_absolute = False
        self.pointer_at = (0.0, 0.0)
        self.pointer_finger = False

    @property
    def width(self):
        return self.owner.width

    @property
    def height(self):
        return self.owner.height

    def move_abs(self, x: float, y: float) -> None:
        self.owner.move_abs(x, y)

    def press_button(self, xbutton: int) -> None:
        if xbutton in self.buttons:
            return
        self.buttons.add(xbutton)
        self.owner.press_button(xbutton)

    def release_button(self, xbutton: int) -> None:
        if xbutton not in self.buttons:
            return
        self.buttons.discard(xbutton)
        self.owner.release_button(xbutton)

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

    def release(self) -> None:
        """This device's buttons and keys, and its gesture: what a device that
        leaves or switches screen must not leave held in an app."""
        self.pointer_finger = False
        self.touch.cancel()
        for button in sorted(self.buttons):
            self.release_button(button)
        for vk in sorted(self.keys):
            # A keycode the keymap has lost since it went down is harmless here.
            self.owner.backend.key(self.owner.keycodes[vk], False)
        self.keys.clear()
        self.scroll_v = self.scroll_h = 0.0
        # Nothing is held any more and no finger is down: forget the device, so a
        # client that never repeats an id cannot grow this map without a bound.
        self.owner.devices.pop(self.name, None)


class Touch:
    """Fingers on the screen as a click, a drag or a scroll.

    One finger: the pointer goes where it lands and nothing is pressed. What a
    move past SLOP of the diagonal does depends on the mode the gesture started
    in (the screen's touch mode, fixed at the first finger down). In drag mode the
    button goes down at the landing point and the pointer follows (a drag); in
    scroll mode the movement turns into wheel notches through the same conversion
    two fingers use. If the finger lifts before it moves, that point is a click.
    In scroll mode a finger held still for HOLD_S starts a drag at the landing
    point instead, so a slider can be grabbed. A second finger makes the gesture
    a scroll in either mode: two fingers' average movement turns into wheel
    notches, natural direction (fingers up scroll down), and a button already
    down goes up first. So a scroll never starts with a click in the app.
    """

    def __init__(self, owner):
        self.owner = owner
        self.fingers = {}
        self.primary = None
        self.start = (0.0, 0.0)
        self.anchor = (0.0, 0.0)
        self.pressed = False
        self.scrolling = False
        self.mode = "drag"  # the screen's touch mode when this gesture started
        self.landed = 0.0
        # Whether a second finger ever joined this gesture. A two-finger scroll is
        # unchanged in both modes, so only a one-finger swipe glides.
        self.multiple = False
        # Recent scroll positions and their times, for the speed at the lift.
        self.trace = collections.deque(maxlen=64)
        self.gliding = False
        self.glide_v = 0.0
        self.glide_h = 0.0
        self.glide_started = 0.0
        self.glide_last = 0.0

    def _now(self):
        return self.owner.owner.clock()

    def _diagonal(self):
        return math.hypot(self.owner.width, self.owner.height)

    def _average(self):
        count = len(self.fingers)
        x = sum(position[0] for position in self.fingers.values()) / count
        y = sum(position[1] for position in self.fingers.values()) / count
        return (x, y)

    def down(self, finger, x, y):
        # A finger landing ends a glide at once, so it cannot keep scrolling under
        # the new gesture (the design: as soon as any finger lands).
        self.stop_glide()
        if finger in self.fingers:
            # Clients reuse pointer ids: a down for a finger still held is a new
            # gesture (its old up was lost), not a move from the old start. The old
            # one ends without a click, then this one starts fresh (I1).
            self.cancel()
        self.fingers[finger] = (x, y)
        if self.primary is None:
            self.primary = finger
            self.start = (x, y)
            # The mode is the screen's, and it is read once: a touch-mode change
            # applies to the next gesture, never to one already in progress.
            self.mode = self.owner.owner.touch_mode
            self.landed = self.owner.owner.clock()
            self.multiple = False
            self.trace.clear()
            self.owner.move_abs(x, y)
            return
        # Second finger: a scroll, never a click, and whatever the first finger
        # already pressed is let go first.
        self.multiple = True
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
        if self.mode == "scroll":
            # The swipe scrolls from where the finger landed, so the movement that
            # crossed the slop counts too; no button is pressed.
            self.scrolling = True
            self.anchor = self.start
            return self._scroll()
        self.owner.move_abs(*self.start)
        self.owner.press_button(1)
        self.pressed = True
        self.owner.move_abs(x, y)

    def tick(self, now: float) -> None:
        """A running glide sends its next notches, slowing down; a still finger in
        scroll mode becomes a drag after HOLD_S, so a slider grabs where the
        finger is. Drag mode has no hold timer."""
        if self.gliding:
            self._glide_tick(now)
        if self.mode != "scroll" or self.pressed or self.scrolling:
            return
        if self.primary is None or now - self.landed < HOLD_S:
            return
        x, y = self.fingers.get(self.primary, self.start)
        if math.hypot(x - self.start[0], y - self.start[1]) >= SLOP * self._diagonal():
            return
        self.owner.move_abs(*self.start)
        self.owner.press_button(1)
        self.pressed = True

    def busy(self) -> bool:
        """Whether a timer is due on this device: a glide running, or a scroll-mode
        finger down that has not yet scrolled or become a hold. Input.wait_s keeps
        the worker's wait short while this is true."""
        if self.gliding:
            return True
        return (self.mode == "scroll" and self.primary is not None
                and not self.pressed and not self.scrolling)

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
                now = self._now()
                velocity = self._glide_velocity(now) if self._may_glide() else None
                self._end()
                if velocity is not None:
                    self._begin_glide(now, velocity)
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
        self.stop_glide()
        self.fingers.clear()
        self.primary = None
        self.pressed = False
        self.scrolling = False
        self.multiple = False
        self.trace.clear()
        # A remainder from the last gesture must not push the next scroll or the
        # app's first notch the wrong way (M3).
        self.owner.scroll_v = self.owner.scroll_h = 0.0

    def _may_glide(self) -> bool:
        """A one-finger scroll-mode swipe glides; a two-finger scroll and a drag do
        not (two fingers are unchanged in both modes)."""
        return self.mode == "scroll" and not self.multiple and not self.pressed

    def _glide_velocity(self, now: float):
        """The finger's speed as Moonlight scroll units per second, from its moves
        in the last GLIDE_WINDOW_S. None when it moved too little to measure, which
        includes a finger that rested before the lift."""
        recent = [sample for sample in self.trace if now - sample[0] <= GLIDE_WINDOW_S]
        if len(recent) < 2:
            return None
        first_at, first = recent[0]
        last_at, last = recent[-1]
        # The samples are when the worker handled the moves, not when the finger
        # moved, so a bunched burst would divide by a near-zero span and invent a
        # huge speed. Treat a shorter span as one frame (GLIDE_MIN_SPAN_S).
        span = max(last_at - first_at, GLIDE_MIN_SPAN_S)
        dx = last[0] - first[0]
        dy = last[1] - first[1]
        # The same conversion _scroll uses, divided by time.
        vertical = dy / span / (SCROLL_STEP * self.owner.height) * NOTCH
        horizontal = -dx / span / (SCROLL_STEP * self.owner.width) * NOTCH
        return (vertical, horizontal)

    def _begin_glide(self, now: float, velocity) -> None:
        vertical, horizontal = velocity
        speed = math.hypot(vertical, horizontal)
        if speed < GLIDE_MIN * NOTCH:
            return
        # Cap the release speed: even with the span floor a bunched burst can still
        # measure faster than any real flick, and the glide must stay a page or two
        # of notches rather than running to the bottom of the list.
        cap = GLIDE_MAX_SPEED * NOTCH
        if speed > cap:
            vertical *= cap / speed
            horizontal *= cap / speed
        self.gliding = True
        self.glide_v = vertical
        self.glide_h = horizontal
        self.glide_started = now
        self.glide_last = now

    def stop_glide(self) -> None:
        """A finger landing, a release or a real mode change ends a glide, and its
        scroll remainder goes with it so it cannot push the next gesture (M3)."""
        if not self.gliding:
            return
        self.gliding = False
        self.glide_v = self.glide_h = 0.0
        self.owner.scroll_v = self.owner.scroll_h = 0.0

    def _glide_tick(self, now: float) -> None:
        if now - self.glide_started >= GLIDE_MAX_S:
            self.stop_glide()
            return
        dt = now - self.glide_last
        if dt <= 0:
            return
        self.glide_last = now
        decay = 0.5 ** ((now - self.glide_started) / GLIDE_HALF_LIFE_S)
        vertical = self.glide_v * decay
        horizontal = self.glide_h * decay
        if math.hypot(vertical, horizontal) < GLIDE_MIN * NOTCH:
            self.stop_glide()
            return
        self.owner.scroll_units(vertical=vertical * dt, horizontal=horizontal * dt)

    def _scroll(self):
        average = self._average()
        dx = average[0] - self.anchor[0]
        dy = average[1] - self.anchor[1]
        self.anchor = average
        self.trace.append((self._now(), average))
        if not dx and not dy:
            return
        # Fingers up (y down) push the content up, which is Moonlight's scroll
        # down (a notch up is +120), so the movement's sign is the wheel's. Sideways
        # is the other way round: fingers to the left move the content left, so the
        # view goes right, which is X's scroll right (button 7), and that is the
        # negated movement (M2).
        self.owner.scroll_units(vertical=dy / (SCROLL_STEP * self.owner.height) * NOTCH,
                                horizontal=-dx / (SCROLL_STEP * self.owner.width) * NOTCH)


class OpQueue:
    """The reader's hand-off to the worker: bounded, and full of moves it drops the
    oldest move rather than anything a finger or a key is holding.

    The socket must be drained as fast as the kernel fills it, or the server's
    sends fail (I1). The worker can still stall (Xwayland or Gamescope hung), and
    then an unbounded queue would collect minutes of stale input in a container
    with a memory cap and replay it at once when X answers (m4). So the queue has a
    limit and one rule: a move is worth nothing once it is old, a held button or
    key is not; a state op is never dropped, and the reader waits for room instead
    (the kernel's ten datagrams then make the server retry, which state ops do).
    """

    def __init__(self, limit: int = QUEUE_LIMIT):
        self.limit = limit
        self.items = collections.deque()
        self.ready = threading.Condition()
        self.dropped = 0  # how many moves the limit has thrown away

    def put(self, datagram: bytes) -> None:
        move = droppable(datagram)
        with self.ready:
            while len(self.items) >= self.limit:
                if self._drop_oldest_move():
                    continue
                if move:
                    # Everything waiting is state, and this datagram is the one
                    # worth nothing: drop it rather than the queue.
                    self.dropped += 1
                    return
                # Only state ops wait. Never drop one: wait for the worker, in
                # slices, so the thread stays responsive (and this is bounded by
                # the state ops the worker can apply).
                self.ready.wait(WORKER_TICK_S / 50)
            self.items.append(datagram)
            self.ready.notify_all()

    def _drop_oldest_move(self) -> bool:
        for index, datagram in enumerate(self.items):
            if droppable(datagram):
                del self.items[index]
                self.dropped += 1
                return True
        return False

    def get(self, timeout=None) -> bytes:
        """The next datagram, or queue.Empty after `timeout` seconds (None waits)."""
        with self.ready:
            if not self.items:
                self.ready.wait(timeout)
            if not self.items:
                raise queue.Empty
            datagram = self.items.popleft()
            self.ready.notify_all()
            return datagram

    def qsize(self) -> int:
        with self.ready:
            return len(self.items)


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
    """The socket's side: datagrams in on a reader thread, applied on a worker.

    `recv` does nothing but copy the datagram into a bounded queue (see OpQueue).
    It has to: the kernel refuses a send once ten datagrams wait, and a dropped
    button-up is a button left held in the app (I1). One worker thread does
    everything that touches the X display, which is the only thread that may use
    the XTest connection.
    """

    def __init__(self, inp: Input):
        self.input = inp
        self.reported = set()
        self.queue = OpQueue()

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

    def read_forever(self, sock: socket.socket) -> None:
        """Only the socket, on its own thread, so a full queue is never the socket's."""
        while True:
            try:
                data = sock.recv(MAX_DATAGRAM)
            except OSError:
                if sock.fileno() < 0:
                    return  # the socket is closed: this thread's work is over
                continue  # a datagram too long for the buffer is not one of ours
            self.queue.put(data)

    def work_forever(self) -> None:
        """Apply what the reader queued, and tick when nothing comes."""
        while True:
            try:
                data = self.queue.get(timeout=self.input.wait_s())
            except queue.Empty:
                self.input.tick()  # the spare keycode's 2 s, with no op to notice
                continue
            self.handle(data)


def main() -> int:
    # Gamescope's child has its own Xwayland on DISPLAY.
    os.environ.setdefault("DISPLAY", ":0")
    path = socket_path()
    try:
        sock = bind(path)
    except OSError as error:
        log(f"cannot bind {path}: {error}")
        return 1
    try:
        backend = Router(XTestBackend(), lambda name: XTestBackend(name, uid=APP_UID))
    except Exception as error:  # noqa: BLE001 - any libX11 failure is the same to us
        log(f"cannot use the X display: {error}")
        return 1
    daemon = Daemon(Input(backend))
    log(f"listening on {path}")
    # Exactly one reader and one worker: an X connection belongs to one thread.
    threading.Thread(target=daemon.read_forever, args=(sock,), name="input-reader", daemon=True).start()
    daemon.work_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
