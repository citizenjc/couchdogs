"""Host keyboards, mice and remotes into the TV's front app (ADR 0038 part 1).

Pads are padd's own (padd.py). Every other input node a person plugs into or
pairs with the host (a USB or Bluetooth keyboard, a mouse, a TV remote, which
the kernel shows as a keyboard, often with a mouse node beside it) is grabbed
here and sent to the screen's input daemon, `couchdogs-input` (ADR 0028), as
the same JSON datagrams the server sends for a streamed device's keyboard and
mouse. One path for every keyboard: the daemon already types into the app in
front, into Steam's own display, and keeps each sender's held keys apart.

Which screen: the TV's, or the device screen the TV shows (the router's join
map, as for the TV's pads). A change of target lets go of everything this
node held on the old one.

Which nodes: only USB and Bluetooth ones. The serio keyboard of a laptop and the
PS/2 keyboard and USB tablet of a virtual machine are the console of the
machine itself (a VM's are the hypervisor's console, vendor 0627 for QEMU's
USB ones), and grabbing them would take the host's own console away.

A lone Escape held 1 s is Home, exactly as the server does it for a streamed
keyboard (server/src/key_hold.cpp, ADR 0033 amended); a remote's Back is
Escape, so its Back held is Home too, like a pad's Back. A remote's Home key
(KEY_HOMEPAGE) is Home at once, like a tap of Guide.

Volume keys (ADR 0038 part 3) never reach the app: they move the TV's own
sound through the runner (POST /volume), which shows the level in the TV's
pill. Always the TV's, also while the TV shows a device: the sound plays there.

Multi-tap (ADR 0038 part 4): a remote's number pad types letters the old
phone way, not predictive. Tapping 2 cycles a, b, c, 2; a pause of
MULTI_TAP_S, another digit or any other key types the letter shown, and the
TV's pill shows the row with that letter marked while it waits (the TV's,
also while the TV shows a device: that is where the person looks). Holding a
digit types the digit itself. Only while an app is in front: on a home (a
screen's shell, whose cards take a PIN) a digit is a digit. Only from a node
that never sent a letter key: a keyboard types its own letters and digits, and
a remote's HID descriptor may claim a whole keyboard, so the capabilities
alone cannot tell them apart.

Never logged: keys, text, movement.
"""
import json
import os
import re
import queue
import select
import socket
import threading
import time
import traceback
import urllib.request
from collections.abc import Callable

# linux/input-event-codes.h
EV_SYN, EV_KEY, EV_REL = 0x00, 0x01, 0x02
SYN_REPORT = 0
REL_X, REL_Y, REL_HWHEEL, REL_WHEEL = 0x00, 0x01, 0x06, 0x08
REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES = 0x0B, 0x0C
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE, BTN_SIDE, BTN_EXTRA = 0x110, 0x111, 0x112, 0x113, 0x114
BTN_SOUTH = 0x130  # a pad: padd.py's
KEY_ESC, KEY_BACK, KEY_HOMEPAGE = 1, 158, 172
KEY_MUTE, KEY_VOLUMEDOWN, KEY_VOLUMEUP = 113, 114, 115
# A remote's mic key: padd grabs the node so its keys reach the app, but this
# one is the voice service's (Task 7, over ATVV), so it goes nowhere here. If
# that service is down, its own pill cannot say so, so padd does.
KEY_VOICECOMMAND = 582
VOICE_TIMEOUT = 1.0
VOICE_UNAVAILABLE = {"op": "toast", "text": "Voice isn't available", "seconds": 4}
VOLUME_KEYS = {KEY_MUTE: "mute", KEY_VOLUMEDOWN: "down", KEY_VOLUMEUP: "up"}
BUS_USB, BUS_BLUETOOTH = 0x03, 0x05
QEMU_VENDOR = 0x0627

# Moonlight's mouse buttons, which the input daemon takes: 1 left, 2 middle,
# 3 right, 4 and 5 the side buttons.
MOUSE_BUTTONS = {BTN_LEFT: 1, BTN_MIDDLE: 2, BTN_RIGHT: 3, BTN_SIDE: 4, BTN_EXTRA: 5}
NOTCH = 120  # one wheel notch in Moonlight's units, as REL_WHEEL_HI_RES counts it

# A remote's digits, KEY_1..KEY_0 and KEY_NUMERIC_0..9, as the digit they are.
DIGIT_KEYS = {2 + i: str(1 + i) for i in range(9)}
DIGIT_KEYS[11] = "0"
DIGIT_KEYS.update({0x200 + i: str(i) for i in range(10)})
LETTER_KEYS = frozenset(list(range(16, 26)) + list(range(30, 39)) + list(range(44, 51)))
# Each digit's letters in a phone's order, the digit last: tap through to type it.
MULTI_TAP = {
    "1": ".,?!'-@1", "2": "abc2", "3": "def3", "4": "ghi4", "5": "jkl5",
    "6": "mno6", "7": "pqrs7", "8": "tuv8", "9": "wxyz9", "0": " 0",
}
MULTI_TAP_S = 1.0    # a pause this long types the letter shown
DIGIT_HOLD_S = 0.8   # a digit held this long types the digit itself

VK_ESCAPE = 0x1B
HOME = "home"  # not a key: Home on the screen

# Linux key codes to Windows virtual-key codes, the daemon's key op. A key not
# here goes nowhere (volume keys are VOLUME_KEYS, the TV's own sound).
KEY_VK = {
    1: 0x1B, 14: 0x08, 15: 0x09, 28: 0x0D, 57: 0x20, 58: 0x14,
    12: 0xBD, 13: 0xBB, 26: 0xDB, 27: 0xDD, 39: 0xBA, 40: 0xDE, 41: 0xC0, 43: 0xDC,
    51: 0xBC, 52: 0xBE, 53: 0xBF, 86: 0xE2,
    29: 0xA2, 97: 0xA3, 42: 0xA0, 54: 0xA1, 56: 0xA4, 100: 0xA5, 125: 0x5B, 126: 0x5C, 127: 0x5D,
    69: 0x90, 70: 0x91, 99: 0x2C, 119: 0x13,
    102: 0x24, 103: 0x26, 104: 0x21, 105: 0x25, 106: 0x27, 107: 0x23, 108: 0x28, 109: 0x22,
    110: 0x2D, 111: 0x2E,
    55: 0x6A, 74: 0x6D, 78: 0x6B, 83: 0x6E, 96: 0x0D, 98: 0x6F,
    71: 0x67, 72: 0x68, 73: 0x69, 75: 0x64, 76: 0x65, 77: 0x66, 79: 0x61, 80: 0x62, 81: 0x63, 82: 0x60,
    87: 0x7A, 88: 0x7B,
    # A remote's keys: Back is Escape (so its hold is Home), OK and Select are
    # Enter, Menu is the context menu key the home reads as Options.
    KEY_BACK: 0x1B, 139: 0x5D, 0x1B6: 0x5D, 0x160: 0x0D, 0x161: 0x0D,
}
KEY_VK.update({2 + i: 0x31 + i for i in range(9)})  # KEY_1..KEY_9
KEY_VK[11] = 0x30                                      # KEY_0
KEY_VK.update({59 + i: 0x70 + i for i in range(10)})  # KEY_F1..KEY_F10
KEY_VK.update({183 + i: 0x7C + i for i in range(12)})  # KEY_F13..KEY_F24
KEY_VK.update({0x200 + i: 0x30 + i for i in range(10)})  # a remote's KEY_NUMERIC_0..9
for row, codes in (("QWERTYUIOP", range(16, 26)), ("ASDFGHJKL", range(30, 39)), ("ZXCVBNM", range(44, 51))):
    KEY_VK.update({code: ord(letter) for letter, code in zip(row, codes)})

# The hold's timing, the server's KeyHold and padd's router (LONG_HOLD, HOLD_NOTICE, TAP_HOLD).
HOLD_S, NOTICE_S, TAP_S = 1.0, 0.15, 0.05
TICK_S = 0.02
# A held volume key steps at most this often: the kernel repeats a Bluetooth
# key every ~33 ms, and each step is a docker exec of pactl in the runner.
VOLUME_REPEAT_S = 0.15
SEND_TIMEOUT = 0.5
LOG_REPEAT = 5.0

TV_RUN_DIR = "/run/couchdogs-tv"
SCREENS_DIR = "/run/couchdogs-screens"
INPUT_SOCKET = "input.sock"
OVERLAY_SOCKET = "couchdogs-overlay.sock"  # the TV's pill (stack/images/screen/overlay.py)


def log(message: str):
    print(f"padd: {message}", flush=True)


def voice_press(url: str, address: str, open_url=urllib.request.urlopen) -> bool:
    """Hand a mic key press to the voice service; whether it took it.

    Some remotes (the BPR3S) never send ATVV's START_SEARCH: their mic button
    is only this HID key, and the voice service opens the mic when padd says
    so. False (no answer, not ready, no ATVV remote with this address) is
    what the TV's pill must say, because the service cannot. padd asks on a
    thread with a short timeout so the reader never waits.
    """
    request = urllib.request.Request(
        url.rstrip("/") + "/press", data=json.dumps({"address": address}).encode(),
        method="POST", headers={"Content-Type": "application/json"})
    try:
        with open_url(request, timeout=VOICE_TIMEOUT) as response:
            body = json.loads(response.read() or b"{}")
    except Exception:  # no answer, an HTTP error, or not JSON
        return False
    return isinstance(body, dict) and body.get("taken") is True


def socket_for(screen: str, tv_dir: str = TV_RUN_DIR, screens_dir: str = SCREENS_DIR) -> str:
    """The input daemon's socket of a screen: the TV's run dir, or a device
    screen's `<device>/run`, the runner's layout (runner/screens.py)."""
    if screen == "tv":
        return os.path.join(tv_dir, INPUT_SOCKET)
    return os.path.join(screens_dir, screen, "run", INPUT_SOCKET)


def kind_of(caps: dict, bus: int, vendor: int, name: str = "") -> tuple[bool, bool] | None:
    """(keys, mouse) for a node this module takes, None for one it leaves
    alone: a pad, anything not on USB or Bluetooth, a VM's console devices,
    Wolf's pads, or a node with neither keys nor a pointer."""
    keys_caps = set(caps.get(EV_KEY, []))
    rel = set(caps.get(EV_REL, []))
    if BTN_SOUTH in keys_caps or name.startswith("Wolf "):
        return None
    if bus not in (BUS_USB, BUS_BLUETOOTH) or vendor == QEMU_VENDOR:
        return None
    keys = (KEY_HOMEPAGE in keys_caps or any(code in KEY_VK for code in keys_caps)
            or any(code in VOLUME_KEYS for code in keys_caps))
    mouse = REL_X in rel and REL_Y in rel and BTN_LEFT in keys_caps
    if not keys and not mouse:
        return None
    return keys, mouse


def device_ident(device) -> str:
    """The physical device a node belongs to: its uniq (a Bluetooth device's
    address, the same on all its nodes), else its phys without the /inputN."""
    uniq = str(getattr(device, "uniq", "") or "")
    if uniq:
        return "uniq:" + uniq
    phys = str(getattr(device, "phys", "") or "")
    return "phys:" + re.sub(r"/input\d+$", "", phys) if phys else ""


def input_kind(caps: dict, keys: bool, mouse: bool) -> str:
    """The indicator's glyph for a taken node: letter keys make a keyboard
    (a remote has none), keys without letters a remote, a pointer alone a mouse."""
    if keys and LETTER_KEYS & set(caps.get(EV_KEY, [])):
        return "keyboard"
    return "remote" if keys else "mouse"


class EscapeHold:
    """A lone Escape held is Home: server/src/key_hold.cpp in Python, so a
    keyboard on the host and one on a streamed device behave the same.

    key() and tick() return what to do, in order: ("key", vk, down) for the
    daemon, ("hold", "hold_start" | "hold_cancel" | "hold_home") for the router.
    """

    IDLE, LONE, PASSED, FIRED, TAP = range(5)

    def __init__(self):
        self.state = self.IDLE
        self.held: set[int] = set()
        self.shown = False
        self.since = 0.0
        self.tap_at = 0.0

    def key(self, vk: int, down: bool, now: float) -> list[tuple]:
        out: list[tuple] = []
        if vk != VK_ESCAPE:
            if down:
                self.held.add(vk)
                if self.state == self.LONE:
                    # Another key while Escape is held: Escape goes on first.
                    out.append(("key", VK_ESCAPE, True))
                    self.state = self.PASSED
                    if self.shown:
                        self.shown = False
                        out.append(("hold", "hold_cancel"))
            else:
                self.held.discard(vk)
            out.append(("key", vk, down))
            return out
        if down:
            if VK_ESCAPE in self.held:
                return out  # a repeat, not a new press
            self.held.add(VK_ESCAPE)
            if self.state == self.TAP:
                out.append(("key", VK_ESCAPE, False))
                self.state = self.IDLE
            if len(self.held) > 1:
                self.state = self.PASSED
                out.append(("key", VK_ESCAPE, True))
            else:
                self.state = self.LONE
                self.since = now
            return out
        self.held.discard(VK_ESCAPE)
        if self.state == self.LONE:
            if self.shown:
                self.shown = False
                out.append(("hold", "hold_cancel"))
            out.append(("key", VK_ESCAPE, True))
            self.tap_at = now + TAP_S
            self.state = self.TAP
        elif self.state == self.PASSED:
            out.append(("key", VK_ESCAPE, False))
            self.state = self.IDLE
        elif self.state == self.FIRED:
            self.state = self.IDLE
        return out

    def tick(self, now: float) -> list[tuple]:
        out: list[tuple] = []
        if self.state == self.LONE:
            held_for = now - self.since
            if held_for >= HOLD_S:
                self.shown = False
                self.state = self.FIRED
                return [("hold", "hold_home")]
            if not self.shown and held_for >= NOTICE_S:
                self.shown = True
                out.append(("hold", "hold_start"))
        if self.state == self.TAP and now >= self.tap_at:
            self.state = self.IDLE
            out.append(("key", VK_ESCAPE, False))
        return out

    def drop(self) -> list[tuple]:
        out = [("hold", "hold_cancel")] if self.shown else []
        self.__init__()
        return out


class MultiTap:
    """A number pad's letters (ADR 0038 part 4). Pure: press(), release() and
    tick() return what to do, in order: ("text", char) to type, ("pick",
    letters, index) to show in the pill."""

    def __init__(self):
        self.digit: str | None = None   # the key being cycled
        self.index = 0
        self.until = 0.0                # when the shown letter is typed
        self.held: str | None = None    # a digit down, for the hold
        self.held_at = 0.0

    def _show(self) -> tuple:
        return ("pick", MULTI_TAP[self.digit], self.index)

    def commit(self) -> list[tuple]:
        """The shown letter is typed now (another key came, or the pause ran out)."""
        if self.digit is None:
            return []
        char = MULTI_TAP[self.digit][self.index]
        self.digit = None
        return [("text", char)]

    def press(self, digit: str, now: float) -> list[tuple]:
        if self.held == digit:
            return []  # a kernel repeat, not a tap
        self.held, self.held_at = digit, now
        if self.digit == digit and now < self.until:
            self.index = (self.index + 1) % len(MULTI_TAP[digit])
            out = []
        else:
            out = self.commit()
            self.digit, self.index = digit, 0
        self.until = now + MULTI_TAP_S
        out.append(self._show())
        return out

    def release(self, digit: str, now: float) -> list[tuple]:
        if self.held == digit:
            self.held = None
            if self.digit == digit:
                self.until = now + MULTI_TAP_S  # the pause starts when the key comes up
        return []

    def tick(self, now: float) -> list[tuple]:
        if self.held is not None and self.held == self.digit and now - self.held_at >= DIGIT_HOLD_S:
            # Held: the digit itself, whatever the taps before it had shown.
            letters = MULTI_TAP[self.digit]
            self.index = len(letters) - 1
            # held stays set, so neither this hold nor the pause fires again.
            return [("pick", letters, self.index)] + self.commit()
        if self.digit is not None and self.held is None and now >= self.until:
            return self.commit()
        return []

    def drop(self):
        """The node went: nothing half typed is typed."""
        self.__init__()


class Sender:
    """One datagram to a screen's input daemon. Never raises: a screen that is
    restarting must not end a keyboard's reader; failures are logged at most
    every LOG_REPEAT s per screen."""

    def __init__(self, path_for: Callable[[str], str] = socket_for, clock=time.monotonic):
        self.path_for = path_for
        self.clock = clock
        self._logged: dict[str, float] = {}
        self._lock = threading.Lock()

    def send(self, screen: str, message: dict) -> bool:
        import json
        data = json.dumps(message, separators=(",", ":")).encode()
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
                s.settimeout(SEND_TIMEOUT)
                s.sendto(data, self.path_for(screen))
            return True
        except OSError as e:
            now = self.clock()
            with self._lock:
                if now - self._logged.get(screen, -LOG_REPEAT) >= LOG_REPEAT:
                    self._logged[screen] = now
                    log(f"input for screen {screen} not taken: {e.__class__.__name__}")
            return False


class Peripheral:
    """One grabbed node: its events become datagrams for the screen the TV's
    input goes to. Pure apart from the callbacks, so tests drive it with their
    own events and clock.

    target() names that screen (router.input_screen), send(screen, message)
    delivers, hold(action) runs a hold or Home through the router, volume(change)
    asks for the TV's sound to go up, down or mute.
    """

    def __init__(self, dev: str, mouse: bool, target: Callable[[], str],
                 send: Callable[[str, dict], bool], hold: Callable[[str], None],
                 hi_res: tuple[bool, bool] = (False, False),
                 volume: Callable[[str], None] = lambda change: None,
                 typing: Callable[[str], bool] = lambda screen: False,
                 pick: Callable[[str, int], None] = lambda letters, index: None,
                 ok_click: Callable[[], bool] = lambda: False,
                 voice_press: Callable[[], bool] = lambda: False,
                 pill: Callable[[str, dict], bool] = lambda screen, message: False,
                 start: Callable[[Callable[[], None]], None] = None):
        self.dev = dev
        self.ok_click = ok_click
        self.voice_press = voice_press
        self.pill = pill
        self.start = start or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self.typing = typing
        self.pick = pick
        self.multi = MultiTap()
        self.keyboard = False  # sent a letter key: its digits are digits
        self.tapped: set[str] = set()  # digits down whose press the multi-tap took
        self.volume = volume
        self.volume_at = float("-inf")
        self.mouse = mouse
        self.target = target
        self.send = send
        self.hold = hold
        self.hi_res_v, self.hi_res_h = hi_res
        self.escape = EscapeHold()
        self.screen: str | None = None
        self.dx = self.dy = self.wheel = self.hwheel = 0

    def _to(self, message: dict):
        screen = self.target()
        if self.screen is not None and screen != self.screen:
            # The TV joined or left a device: what this node held there is let go.
            self.send(self.screen, {"op": "release", "dev": self.dev})
        self.screen = screen
        self.send(screen, dict(message, dev=self.dev))

    def _run(self, actions: list[tuple]):
        for action in actions:
            if action[0] == "key":
                self._to({"op": "key", "vk": action[1], "down": action[2]})
            elif action[0] == "text":
                self._to({"op": "text", "text": action[1]})
            elif action[0] == "pick":
                self.pick(action[1], action[2])
            else:
                self.hold(action[1])

    def _multi_tap(self, code: int, value: int, now: float) -> bool:
        """A digit for the multi-tap, True when it took it. A digit pressed
        while letters are not wanted (a keyboard, a home in front) is a key."""
        digit = DIGIT_KEYS.get(code)
        if digit is None:
            return False
        if value == 0:
            if digit not in self.tapped:
                return False  # its press went to the app as a key
            self.tapped.discard(digit)
            self._run(self.multi.release(digit, now))
            return True
        if value == 2:
            return digit in self.tapped  # a repeat goes where its press went
        if self.keyboard or not self.typing(self.target()):
            return False
        self.tapped.add(digit)
        self._run(self.multi.press(digit, now))
        return True

    def event(self, etype: int, code: int, value: int, now: float):
        if etype == EV_KEY:
            if code in LETTER_KEYS:
                self.keyboard = True
            if self._multi_tap(code, value, now):
                return
            if value == 1:
                # Any other key or button types the letter shown first.
                self._run(self.multi.commit())
            if code == BTN_LEFT and self.mouse and self.ok_click():
                # An air-mouse remote's OK is its pointer's left button; the
                # gyro moves the pointer all the time, so a click would land
                # wherever it drifted. It is the remote's OK: Enter.
                if value in (0, 1):
                    self._flush()
                    self._run(self.escape.key(0x0D, value == 1, now))
                return
            if code in MOUSE_BUTTONS and self.mouse:
                if value in (0, 1):
                    self._flush()
                    self._to({"op": "button", "button": MOUSE_BUTTONS[code], "down": value == 1})
                return
            if code == KEY_VOICECOMMAND:
                # The mic key starts a voice take: the voice service opens
                # the remote's mic over ATVV. It never reaches the app and
                # never blocks the reader.
                if value == 1:
                    self.start(self._voice_press)
                return
            if code == KEY_HOMEPAGE:
                if value == 1:
                    self.hold("hold_home")
                return
            change = VOLUME_KEYS.get(code)
            if change is not None:
                # A held up or down steps on; a held mute is one flip.
                repeat = value == 2 and change != "mute" and now - self.volume_at >= VOLUME_REPEAT_S
                if value == 1 or repeat:
                    self.volume_at = now
                    self.volume(change)
                return
            vk = KEY_VK.get(code)
            if vk is not None:
                # A kernel repeat (2) is a press again, as Moonlight sends a held key.
                self._run(self.escape.key(vk, value != 0, now))
        elif etype == EV_REL and self.mouse:
            if code == REL_X:
                self.dx += value
            elif code == REL_Y:
                self.dy += value
            elif code == REL_WHEEL_HI_RES and self.hi_res_v:
                self.wheel += value
            elif code == REL_WHEEL and not self.hi_res_v:
                self.wheel += value * NOTCH
            elif code == REL_HWHEEL_HI_RES and self.hi_res_h:
                self.hwheel += value
            elif code == REL_HWHEEL and not self.hi_res_h:
                self.hwheel += value * NOTCH
        elif etype == EV_SYN and code == SYN_REPORT:
            self._flush()

    def _flush(self):
        if self.dx or self.dy:
            self._to({"op": "rel", "dx": self.dx, "dy": self.dy})
        if self.wheel:
            self._to({"op": "scroll", "dy": self.wheel})
        if self.hwheel:
            self._to({"op": "hscroll", "dx": self.hwheel})
        self.dx = self.dy = self.wheel = self.hwheel = 0

    def tick(self, now: float):
        self._run(self.escape.tick(now))
        self._run(self.multi.tick(now))

    def _voice_press(self):
        """A mic key press: hand it to the voice service, say so if it can't."""
        try:
            if not self.voice_press():
                self.pill("tv", dict(VOICE_UNAVAILABLE))
        except Exception as e:  # a press must never end a node's reader
            log(f"voice press failed: {e.__class__.__name__}")

    def gone(self):
        """The node went away: the hold's pill goes, and the app lets go of
        everything it held."""
        for action in self.escape.drop():
            self.hold(action[1])
        self.multi.drop()
        self.tapped.clear()
        if self.screen is not None:
            self.send(self.screen, {"op": "release", "dev": self.dev})


class Volume:
    """Posts volume changes to the runner (POST /volume) from one worker
    thread, so a node's reader never waits for a docker exec. A bounded queue:
    a press lost while the runner is slow is better than a level that keeps
    moving after the key was let go."""

    def __init__(self, runner_url: str, post: Callable[[str, dict], bool]):
        self.url = runner_url.rstrip("/") + "/volume"
        self.post = post
        self._queue: queue.Queue = queue.Queue(maxsize=4)
        self._failing = False
        threading.Thread(target=self._work, name="volume", daemon=True).start()

    def change(self, change: str):
        try:
            self._queue.put_nowait(change)
        except queue.Full:
            pass

    def _work(self):
        while True:
            change = self._queue.get()
            try:
                ok = self.post(self.url, {"change": change})
            except Exception:  # noqa: BLE001  never end the worker
                ok = False
            if not ok and not self._failing:
                log(f"volume: {self.url} did not take it")
            self._failing = not ok


def _open(path: str):
    import evdev  # only in the image: the tests use fakes
    return evdev.InputDevice(path)


class Peripherals:
    """Finds, grabs and reads the host's keyboards, mice and remotes; padd's
    scan loop calls scan() beside Pads.scan(). Nothing with TV=off: there is no
    TV screen for them (ADR 0032)."""

    def __init__(self, router, sender: Sender | None = None, is_physical=None, tv: bool = True,
                 open_device=_open, list_nodes=None, start_reader=None, clock=time.monotonic,
                 volume: Callable[[str], None] = lambda change: None, pill_sender: Sender | None = None,
                 voice_press: Callable[[str], bool] = lambda address: False):
        import glob
        self.router = router
        self.volume = volume
        self.voice_press = voice_press
        self.sender = sender or Sender()
        self.pill = pill_sender or Sender(lambda _screen: os.path.join(TV_RUN_DIR, OVERLAY_SOCKET))
        self.is_physical = is_physical or (lambda path: True)
        self.tv = tv
        self.open_device = open_device
        self.list_nodes = list_nodes or (lambda: sorted(glob.glob("/dev/input/event*")))
        self.start_reader = start_reader or self._thread
        self.clock = clock
        self._lock = threading.Lock()
        self._taken: dict[str, tuple] = {}
        self._kinds: dict[str, str] = {}
        self._skip: set[str] = set()
        self._ident: dict[str, str] = {}  # path -> the physical device it belongs to
        self._remote_keys: set[str] = set()  # devices with a key node that has a Back key

    def count(self) -> int:
        """The host keyboard, mouse or remote nodes held now (POST /inputs)."""
        with self._lock:
            return len(self._taken)

    def kinds(self) -> list[str]:
        """What each held node is, for the controller indicator: "keyboard",
        "remote" or "mouse". An air-mouse remote (the BPR3S) is one device with
        a key node that has letters and a pointer node: it shows once, as a remote."""
        with self._lock:
            kinds, remotes = [], set()
            for path in sorted(self._taken):
                ident = self._ident.get(path)
                if ident and ident in self._remote_keys:
                    if ident not in remotes:
                        remotes.add(ident)
                        kinds.append("remote")
                    continue
                kinds.append(self._kinds.get(path, "remote"))
            return kinds

    def _is_remote_pointer(self, path: str) -> bool:
        """A pointer node whose device also has a key node with a Back key: an
        air-mouse remote (the BPR3S), whose OK comes as the pointer's left
        button. A PC keyboard with a touchpad has no Back key."""
        with self._lock:
            ident = self._ident.get(path)
            return bool(ident) and ident in self._remote_keys

    def _pick(self, letters: str, index: int):
        self.pill.send("tv", {"op": "pick", "letters": letters, "index": index,
                              "seconds": MULTI_TAP_S})

    def _thread(self, path: str):
        threading.Thread(target=self.read, args=(path,), name=f"input {path}", daemon=True).start()

    def scan(self):
        if not self.tv:
            return
        nodes = set(self.list_nodes())
        with self._lock:
            self._skip &= nodes
            new = sorted(n for n in nodes if n not in self._skip and n not in self._taken)
        for path in new:
            self._take(path)

    def _take(self, path: str):
        if not self.is_physical(path):
            self._skip.add(path)
            return
        try:
            device = self.open_device(path)
        except OSError:
            self._skip.add(path)
            return
        try:
            caps = device.capabilities(absinfo=False)
            info = device.info
            name = str(getattr(device, "name", "") or "")
            kind = kind_of(caps, info.bustype, info.vendor, name)
            if kind is None:
                device.close()
                self._skip.add(path)
                return
            device.grab()  # the host's console and every app must not read it too
        except OSError as e:
            log(f"cannot grab {path}: {e}")
            device.close()
            self._skip.add(path)
            return
        keys, mouse = kind
        rel = set(caps.get(EV_REL, []))
        ident = device_ident(device)
        address = str(getattr(device, "uniq", "") or "")  # a Bluetooth remote's address
        dev = "host:" + os.path.basename(path)
        peripheral = Peripheral(dev, mouse, lambda: self.router.input_screen("tv"), self.sender.send,
                                lambda action: self.router.key_hold("tv", action),
                                (REL_WHEEL_HI_RES in rel, REL_HWHEEL_HI_RES in rel),
                                self.volume, self.router.typing_on, self._pick,
                                lambda: self._is_remote_pointer(path),
                                lambda: self.voice_press(address), self.pill.send)
        with self._lock:
            self._taken[path] = (device, peripheral)
            self._ident[path] = ident
            if ident and keys and KEY_BACK in set(caps.get(EV_KEY, [])):
                self._remote_keys.add(ident)
            self._kinds[path] = input_kind(caps, keys, mouse)
        what = " and ".join(w for w, on in (("keys", keys), ("pointer", mouse)) if on)
        log(f"input {path} ({name}): {what} to the TV's front app")
        self.start_reader(path)

    def read(self, path: str):
        device, peripheral = self._taken[path]
        try:
            while True:
                ready, _, _ = select.select([device.fd], [], [], TICK_S)
                if ready:
                    try:
                        events = list(device.read())
                    except BlockingIOError:
                        events = []
                    now = self.clock()
                    for event in events:
                        peripheral.event(event.type, event.code, event.value, now)
                peripheral.tick(self.clock())
        except OSError:
            pass  # unplugged (ENODEV)
        except Exception:  # noqa: BLE001  one bad node must not stop the others
            log(f"input {path} reader failed:\n" + traceback.format_exc().rstrip())
        finally:
            with self._lock:
                self._taken.pop(path, None)
                self._kinds.pop(path, None)
                ident = self._ident.pop(path, None)
                if ident and ident not in self._ident.values():
                    self._remote_keys.discard(ident)
            try:
                peripheral.gone()
            except Exception as e:  # noqa: BLE001
                log(f"input {path}: release failed: {e}")
            try:
                device.close()
            except OSError:
                pass
            log(f"input {path} gone")
