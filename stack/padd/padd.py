#!/usr/bin/env python3
"""padd: the pad daemon (ADR 0013).

Grabs every real pad on the host (EVIOCGRAB, so no app reads it directly)
and feeds one inputtino virtual Xbox pad per player into the app container
in front; router.py decides where each state goes. A virtual pad is
hot-plugged into its container the way Wolf does it (hotplug.py), so apps
see it appear like a pad plugged in.

Threads: one reader per real pad, a 1 s scan for new pads, a ~20 ms tick for
the router (Guide holds and taps), the reader for remote pads (below), and the
HTTP API the runner calls:

  POST /front  {"screen", "container", "gesture"}   that container gets the pads
               optional "pads": "one" gives it one shared pad (Chromium apps)
  POST /forget {"container"}                         the container stopped
  GET  /voice                                        {"screen": ...}: where the
               TV's input goes, for the voice service (Task 7)

Remote pads (M6a Task 9): the Moonlight server's control channel decrypts the
pads of a device streaming to it and forwards them here as JSON datagrams on
the Unix socket `<PADD_SOCKET_DIR>/remote.sock` (padd binds it): `arrive`,
`state` and `leave` for one Moonlight pad number. Each becomes a router real
under `remote:<device>:<pad>` on screen `<device>`, so it is plugged into that
device's screen only, never into the TV's, and Guide goes Home there. A device's
keyboard gets the same hold a lone Back gives it (ADR 0033, amended):
`hold_start`, `hold_cancel` and `hold_home` say what a lone Escape is doing, and
the router runs the pill and the Home a pad already gets. Rumble travels the
other way: a remote pad's virtual pad rumbles its device, so padd sends
`{"op":"rumble",...}` to `<PADD_SOCKET_DIR>/server.sock` (the server binds that
one). A socket the other side has not bound yet is not an error: rumble is
dropped until it appears, so either side can restart alone.

No error may end a thread: the pads are how the person on the couch gets
Home. Readers and handlers log and carry on.

The virtual pad keeps Wolf's identity (name "Wolf X-Box One (virtual) pad",
045E:02EA version 0408, inputtino's default), so emulator mappings made for
Wolf keep working.
"""
import functools
import glob
import json
import os
import queue
import re
import shutil
import signal
import socket
import sys
import threading
import time
import traceback
import urllib.request
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import sdlmap
from peripherals import Peripherals, Volume, voice_press
from dockerapi import Docker, DockerError
from hotplug import announce_cmd, clear_cmd, hwdb_remove_cmd, hwdb_write_cmd, plug_cmd, udev_events, unplug_cmd
from router import (A, B, BACK, DEVICE_RE, DPAD_DOWN, DPAD_LEFT, DPAD_RIGHT, DPAD_UP, HOME,
                    LEFT_BUTTON, LEFT_STICK, LONG_HOLD, MAX_PLAYERS, PADS_MODES, RIGHT_BUTTON,
                    RIGHT_STICK, SCREEN_TV, START, X, Y, PadState, Router)

# Linux input event codes (linux/input-event-codes.h). Kept here so the tests
# need neither the evdev module nor a kernel.
EV_SYN, EV_KEY, EV_ABS, EV_FF = 0x00, 0x01, 0x03, 0x15
SYN_REPORT, SYN_DROPPED = 0, 3
BTN_SOUTH, BTN_EAST, BTN_NORTH, BTN_WEST = 0x130, 0x131, 0x133, 0x134
BTN_TL, BTN_TR, BTN_TL2, BTN_TR2 = 0x136, 0x137, 0x138, 0x139
BTN_SELECT, BTN_START, BTN_MODE, BTN_THUMBL, BTN_THUMBR = 0x13A, 0x13B, 0x13C, 0x13D, 0x13E
BTN_DPAD_UP, BTN_DPAD_DOWN, BTN_DPAD_LEFT, BTN_DPAD_RIGHT = 0x220, 0x221, 0x222, 0x223
ABS_X, ABS_Y, ABS_Z, ABS_RX, ABS_RY, ABS_RZ = 0x00, 0x01, 0x02, 0x03, 0x04, 0x05
ABS_GAS, ABS_BRAKE = 0x09, 0x0A
ABS_HAT0X, ABS_HAT0Y = 0x10, 0x11
FF_RUMBLE = 0x50

# Inverse of inputtino's XboxOneJoypad::set_pressed_buttons: inputtino writes
# X as BTN_NORTH and Y as BTN_WEST (xpad's BTN_X/BTN_Y), so a pad that follows
# xpad reads back unchanged.
BUTTONS = {
    BTN_SOUTH: A, BTN_EAST: B, BTN_NORTH: X, BTN_WEST: Y,
    BTN_TL: LEFT_BUTTON, BTN_TR: RIGHT_BUTTON,
    BTN_SELECT: BACK, BTN_START: START, BTN_MODE: HOME,
    BTN_THUMBL: LEFT_STICK, BTN_THUMBR: RIGHT_STICK,
    BTN_DPAD_UP: DPAD_UP, BTN_DPAD_DOWN: DPAD_DOWN, BTN_DPAD_LEFT: DPAD_LEFT, BTN_DPAD_RIGHT: DPAD_RIGHT,
}
STICK_MIN, STICK_MAX = -32768, 32767  # inputtino's stick range
TRIGGER_MAX = 255                     # inputtino's trigger range (0..255)

SCAN_EVERY = 1.0   # s
TICK_EVERY = 0.02  # s, router.tick(): Guide holds and taps
INPUTS_EVERY = 1.0  # s: how often padd tells the runner which inputs play where
MAC = re.compile(r"^[0-9A-F]{2}(?::[0-9A-F]{2}){5}$")  # a Bluetooth pad's HID uniq
# A pad's face-button family, for the shell's labels (ADR 0046). The mapping is
# by maker, not by how a particular pad numbers its buttons: padd maps positions
# (the bottom face button is OK), so only the printed letters change.
PAD_FAMILIES = ("xbox", "playstation", "nintendo")
VENDOR_FAMILIES = {0x054C: "playstation", 0x057E: "nintendo"}  # Sony, Nintendo


def pad_family(vendor: int | None) -> str:
    """The family of a host pad from its USB/Bluetooth vendor id; anything
    unknown (and a device with no id) reads as Xbox."""
    return VENDOR_FAMILIES.get(vendor, "xbox")
INPUTS_REPEAT = 30.0  # s: the same inputs go again, for a restarted runner
EXEC_TIMEOUT = 5   # s per Docker API call
RETRY_AFTER = 2.0  # s before a container whose pad plug failed is tried again
LOG_REPEAT = 5.0   # s: the same error is logged at most this often
SECOND_ADD_AFTER = 3.0  # s after a plug into a shell: its "add" uevent again (needs_second_add)
GO_HOME_TIMEOUT = 2
MAX_BODY = 64 * 1024
GESTURES = ("short", "long")
WOLF_NAME_PREFIX = "Wolf "  # Wolf's own pads (remote clients): never grabbed

# The server's remote pad sockets (M6a Task 9). padd binds remote.sock for the
# arrive/state/leave datagrams and sends rumble to server.sock, which the server
# binds; the directory is a volume both containers share.
DEFAULT_SOCKET_DIR = "/run/couchdogs-padd"
REMOTE_SOCKET = "remote.sock"
SERVER_SOCKET = "server.sock"
MAX_DATAGRAM = 8192
MAX_REMOTE_PAD = 3  # Moonlight's controller numbers are 0..3
# A device's keyboard hold (ADR 0033, amended): a lone Escape, which the server
# holds back from the app. They carry no pad number, so the router runs them as
# the hold a lone Back starts.
KEY_HOLD_OPS = ("hold_start", "hold_cancel", "hold_home")

# Moonlight's controller button flags (moonlight/control.hpp CONTROLLER_BTN at
# dfbcda0). A pad's flags are 32 bits: button_flags in the low half and
# buttonFlags2 in the high half (Sunshine's extension). Every button a pad has
# is inputtino's own bit already, so a remote pad needs no translation beyond
# the names. Paddles, touchpad and misc are flags without an inputtino button:
# a pad-only console drops them.
HOME_FLAG = 0x0400  # Moonlight's SPECIAL_FLAG, which is Guide
MOONLIGHT_BUTTONS = {
    "UP": (0x0001, DPAD_UP),
    "DOWN": (0x0002, DPAD_DOWN),
    "LEFT": (0x0004, DPAD_LEFT),
    "RIGHT": (0x0008, DPAD_RIGHT),
    "START": (0x0010, START),
    "BACK": (0x0020, BACK),
    "LS": (0x0040, LEFT_STICK),
    "RS": (0x0080, RIGHT_STICK),
    "LB": (0x0100, LEFT_BUTTON),
    "RB": (0x0200, RIGHT_BUTTON),
    "GUIDE": (HOME_FLAG, HOME),
    "A": (0x1000, A),
    "B": (0x2000, B),
    "X": (0x4000, X),
    "Y": (0x8000, Y),
}


def moonlight_buttons(flags: int) -> dict[str, int]:
    """The PadState button bits a Moonlight pad's flags hold, by name. Guide
    (Moonlight's SPECIAL_FLAG) is HOME, which the router turns into Home."""
    return {name: bit for name, (flag, bit) in MOONLIGHT_BUTTONS.items() if flags & flag}


def log(message: str):
    print(f"padd: {message}", file=sys.stderr, flush=True)


class PaddError(Exception):
    pass


# -- reading a real pad --

def _scaled(info, lo: int, hi: int) -> int:
    """The axis value mapped linearly from its absinfo range onto lo..hi."""
    if info.max <= info.min:
        return 0 if lo < 0 else lo
    value = min(max(info.value, info.min), info.max)
    return lo + round((value - info.min) * (hi - lo) / (info.max - info.min))


def _clamp_stick(v: int) -> int:
    return min(max(v, STICK_MIN), STICK_MAX)


def read_state(device, axes: set[int] | None = None) -> PadState:
    """The pad's current state, in inputtino's terms, for a pad that is not
    in SDL_GameControllerDB (known pads are read by sdlmap, ADR 0014): the
    buttons are taken to follow xpad's layout.

    Reads the kernel's state (pressed keys, absinfo values) rather than
    adding up events, so a SYN_DROPPED or a missed event heals on the next
    report. `axes` is the device's EV_ABS codes (looked up when not given).

    Two axis layouts are common: xpad and most drivers put the right stick on
    RX/RY and the triggers on Z/RZ; Xbox pads over Bluetooth through
    hid-microsoft put the triggers on BRAKE/GAS and the right stick on Z/RZ.
    """
    if axes is None:
        axes = set(device.capabilities(absinfo=False).get(EV_ABS, []))
    pressed = set(device.active_keys())
    buttons = 0
    for code, bit in BUTTONS.items():
        if code in pressed:
            buttons |= bit

    def value(code: int, lo: int, hi: int) -> int:
        return _scaled(device.absinfo(code), lo, hi) if code in axes else 0

    hat_x, hat_y = value(ABS_HAT0X, -1, 1), value(ABS_HAT0Y, -1, 1)
    if hat_x < 0:
        buttons |= DPAD_LEFT
    elif hat_x > 0:
        buttons |= DPAD_RIGHT
    if hat_y < 0:
        buttons |= DPAD_UP
    elif hat_y > 0:
        buttons |= DPAD_DOWN

    if ABS_BRAKE in axes or ABS_GAS in axes:
        lt_axis, rt_axis = ABS_BRAKE, ABS_GAS
        rs_axes = (ABS_RX, ABS_RY) if ABS_RX in axes else (ABS_Z, ABS_RZ)
    else:
        lt_axis, rt_axis = ABS_Z, ABS_RZ
        rs_axes = (ABS_RX, ABS_RY)

    def trigger(axis: int, button: int) -> int:
        if axis in axes:
            return value(axis, 0, TRIGGER_MAX)
        return TRIGGER_MAX if button in pressed else 0  # pads with digital triggers only

    def stick(ax: int, ay: int) -> tuple[int, int]:
        # PadState's y is up-positive: inputtino writes ABS_Y = -y.
        return (_clamp_stick(value(ax, STICK_MIN, STICK_MAX)),
                _clamp_stick(-value(ay, STICK_MIN, STICK_MAX)))

    return PadState(buttons=buttons, lt=trigger(lt_axis, BTN_TL2), rt=trigger(rt_axis, BTN_TR2),
                    ls=stick(ABS_X, ABS_Y), rs=stick(*rs_axes))


def load_sdl_db(path: str) -> dict[str, str]:
    """SDL_GameControllerDB's Linux entries, or {} (every pad read as xpad)
    when the file cannot be read: a bad DB must never stop padd."""
    try:
        db = sdlmap.load(path)
    except (OSError, ValueError) as e:  # UnicodeDecodeError is a ValueError
        log(f"cannot read the controller database {path} ({e}): every pad uses the xpad layout")
        return {}
    log(f"controller database {path}: {len(db)} Linux pads")
    return db


def _mapping_for(device, caps, db: dict[str, str]):
    """The pad's SDL mapping, or None when it is not in the DB."""
    info = getattr(device, "info", None)
    if info is None or not db:
        return None
    try:
        return sdlmap.for_device(db, info, caps.get(EV_KEY, []), caps.get(EV_ABS, []))
    except Exception as e:  # noqa: BLE001  a bad DB line must not cost the pad
        log(f"SDL mapping failed, xpad layout: {e!r}")
        return None


def is_physical(path: str, sysfs: str = "/sys") -> bool:
    """True when /dev/input/eventN may be a real pad. uinput devices (our
    virtual pads, Wolf's) live under /devices/virtual/input/ and are skipped,
    or padd would grab its own output. Not all of /devices/virtual/: BlueZ
    puts Bluetooth LE pads on uhid, under /devices/virtual/misc/uhid/."""
    link = os.path.join(sysfs, "class", "input", os.path.basename(path), "device")
    if not os.path.exists(link):
        return False
    real = os.path.realpath(link)
    return not real.startswith(os.path.join(os.path.realpath(sysfs), "devices", "virtual", "input") + "/")


def is_wolfs(device) -> bool:
    """Wolf's pads for remote clients (uhid, so not caught by the path check)
    are named "Wolf ..."; they belong to the remote player, not to padd."""
    return str(getattr(device, "name", "") or "").startswith(WOLF_NAME_PREFIX)


def tv_on(env=os.environ) -> bool:
    """Whether this install has a TV (ADR 0032). `TV=off` in .env means
    compose left screen-tv out, so a pad plugged into the host has no front to
    play on; a missing key means on."""
    return (env.get("TV") or "on").strip().lower() != "off"


def _open_device(path: str):
    import evdev  # only in the image: the tests use fakes
    return evdev.InputDevice(path)


def _rumble_effect(effect_id: int, strong: int, weak: int):
    from evdev import ecodes, ff
    # Long enough to outlast any update; inputtino reports (0, 0) when it ends.
    return ff.Effect(ecodes.FF_RUMBLE, effect_id, 0, ff.Trigger(0, 0), ff.Replay(0xFFFF, 0),
                     ff.EffectType(ff_rumble_effect=ff.Rumble(strong_magnitude=strong, weak_magnitude=weak)))


class _RealPad:
    def __init__(self, device, player: int, axes: set[int], ff: bool, mapping=None,
                 family: str = "xbox"):
        self.mapping = mapping  # sdlmap.Mapping, or None: read as xpad (read_state)
        self.device = device
        self.player = player
        self.axes = axes
        self.ff = ff
        self.family = family  # "xbox", "playstation" or "nintendo" (ADR 0046)
        self.effect: int | None = None
        self.lock = threading.Lock()


class Pads:
    """Finds, grabs and reads the real pads.

    `tv=False` (TV=off in .env, ADR 0032) means the install has no TV screen:
    a pad plugged into the host has nowhere to play (its pads belong to screen
    "tv", router.py), so it is left alone and logged once per node. Remote
    devices' pads come from the server, not from here, and are unaffected.
    """

    def __init__(self, router, open_device=_open_device, sysfs: str = "/sys",
                 list_nodes: Callable[[], list[str]] = lambda: sorted(glob.glob("/dev/input/event*")),
                 start_reader: Callable[[str], None] | None = None, clock=time.monotonic,
                 sdl_db: dict[str, str] | None = None, tv: bool = True):
        self.router = router
        self.open_device = open_device
        self.sysfs = sysfs
        self.list_nodes = list_nodes
        self.start_reader = start_reader or self._thread
        self.clock = clock
        self.sdl_db = sdl_db or {}
        self.tv = tv
        self._lock = threading.Lock()
        self._pads: dict[str, _RealPad] = {}
        self._skip: set[str] = set()  # not a pad: left alone until the node goes away
        self._logged: dict[str, float] = {}

    def _thread(self, path: str):
        threading.Thread(target=self.read, args=(path,), name=f"pad {path}", daemon=True).start()

    def _error(self, message: str):
        """Logs, but the same message at most every LOG_REPEAT s: a broken app
        would otherwise log on every pad event."""
        now = self.clock()
        with self._lock:
            if now - self._logged.get(message, -LOG_REPEAT) < LOG_REPEAT:
                return
            self._logged[message] = now
        log(message)

    def scan(self):
        nodes = set(self.list_nodes())
        with self._lock:
            self._skip &= nodes
            new = sorted(n for n in nodes if n not in self._skip and n not in self._pads)
        for path in new:
            self._take(path)

    def _take(self, path: str):
        if not is_physical(path, self.sysfs):
            self._skip.add(path)
            return
        try:
            device = self.open_device(path)
        except OSError as e:
            log(f"cannot open {path}: {e}")
            self._skip.add(path)
            return
        try:
            caps = device.capabilities(absinfo=False)
            if is_wolfs(device) or BTN_SOUTH not in caps.get(EV_KEY, []):
                device.close()
                self._skip.add(path)
                return
            if not self.tv:
                # No TV (ADR 0032): a host pad would play on the TV's front,
                # which does not exist here. Left ungrabbed for the host, and
                # said once per node (a replug is a new node). Checked after
                # the pad test, so a keyboard is not logged as a pad.
                log(f"no TV: host pad {getattr(device, 'name', '?')} ignored")
                device.close()
                self._skip.add(path)
                return
            device.grab()  # apps must not read it too: only the app in front gets input
        except OSError as e:
            log(f"cannot grab {path}: {e}")
            device.close()
            self._skip.add(path)
            return
        mapping = _mapping_for(device, caps, self.sdl_db)
        player = self.router.real_added(path)
        info = getattr(device, "info", None)
        family = pad_family(getattr(info, "vendor", None))
        pad = _RealPad(device, player, set(caps.get(EV_ABS, [])), FF_RUMBLE in caps.get(EV_FF, []),
                       mapping, family)
        with self._lock:
            self._pads[path] = pad
        name = getattr(device, "name", "?")
        if mapping is not None:
            log(f'pad {path} ({name}) is player {player}, uses SDL mapping "{mapping.name}"')
        else:
            log(f"pad {path} ({name}) is player {player}, not in the controller database, xpad layout")
        self.start_reader(path)

    def read(self, path: str):
        """Until the pad goes away: a state per SYN_REPORT to the router."""
        pad = self._pads[path]
        guide = pad.mapping.guide_keys() if pad.mapping else {BTN_MODE}
        try:
            for event in pad.device.read_loop():
                # Raw Guide and lost events, to tell a tap the pad never sent
                # from one sent and lost before the state below was read.
                if event.type == EV_KEY and event.code in guide and event.value in (0, 1):
                    log(f"pad player {pad.player}: guide key {'down' if event.value else 'up'}")
                elif event.type == EV_SYN and event.code == SYN_DROPPED:
                    log(f"pad player {pad.player}: the kernel dropped events (SYN_DROPPED)")
                if event.type != EV_SYN or event.code != SYN_REPORT:
                    continue
                state = pad.mapping.read(pad.device) if pad.mapping else read_state(pad.device, pad.axes)
                try:
                    self.router.update(path, state)
                except Exception as e:  # noqa: BLE001  an app's failure must not stop the pad
                    self._error(f"pad {path}: {e}")
        except OSError:
            pass  # unplugged (ENODEV)
        except Exception:  # noqa: BLE001
            log(f"pad {path} reader failed:\n" + traceback.format_exc().rstrip())
        finally:
            with self._lock:
                self._pads.pop(path, None)
            try:
                self.router.real_removed(path)
            except Exception as e:  # noqa: BLE001
                log(f"pad {path}: release failed: {e}")
            try:
                pad.device.close()
            except OSError:
                pass
            log(f"pad {path} (player {pad.player}) gone")

    def count(self) -> int:
        """The physical pads held now (POST /inputs, ADR 0038 amendment)."""
        with self._lock:
            return len(self._pads)

    def battery(self, path: str) -> tuple[int | None, bool]:
        """(percent, charging) from the kernel's power_supply under the pad's
        HID device, (None, False) when the pad's driver reports none. Read on
        each pass: it is a few small sysfs files."""
        node = os.path.basename(path)
        for supply in sorted(glob.glob(os.path.join(
                self.sysfs, "class/input", node, "device/device/power_supply/*"))):
            try:
                with open(os.path.join(supply, "capacity")) as f:
                    percent = int(f.read().strip())
            except (OSError, ValueError):
                continue
            try:
                with open(os.path.join(supply, "status")) as f:
                    charging = f.read().strip() == "Charging"
            except OSError:
                charging = False
            return min(max(percent, 0), 100), charging
        return None, False

    def address(self, path: str) -> str | None:
        """The pad's Bluetooth address (its HID uniq, AA:BB:CC:DD:EE:FF) or
        None for a wired or unknown pad. The runner matches it to BlueZ's
        battery when the kernel has none (home polish 4)."""
        node = os.path.basename(path)
        try:
            with open(os.path.join(self.sysfs, "class/input", node, "device/uniq")) as f:
                uniq = f.read().strip().upper()
        except OSError:
            return None
        return uniq if MAC.match(uniq) else None

    def family(self, path: str) -> str:
        """The pad's face-button family, from the maker its kernel info names
        (ADR 0046). A path padd does not hold reads as Xbox."""
        with self._lock:
            pad = self._pads.get(path)
        return pad.family if pad is not None else "xbox"

    def rumble(self, player: int, low: int, high: int):
        """inputtino's rumble callback for a virtual pad, forwarded to the
        player's real pad when it has force feedback."""
        with self._lock:
            pad = next((p for p in self._pads.values() if p.player == player), None)
        if pad is None or not pad.ff:
            return
        strong, weak = (min(max(int(v), 0), 0xFFFF) for v in (low, high))
        with pad.lock:
            try:
                if strong == 0 and weak == 0:
                    if pad.effect is not None:
                        pad.device.write(EV_FF, pad.effect, 0)
                    return
                effect_id = -1 if pad.effect is None else pad.effect
                pad.effect = pad.device.upload_effect(_rumble_effect(effect_id, strong, weak))
                pad.device.write(EV_FF, pad.effect, 1)
            except OSError as e:
                self._error(f"rumble on player {player}: {e}")


# -- the virtual pad --

class InputtinoPad:
    """router.VirtualPad over inputtino's XBoxOneJoypad. Sends only what
    changed: each inputtino call is its own SYN_REPORT."""

    def __init__(self, joypad, rumble: Callable[[int, int], None], sticks):
        self._joy = joypad
        self._ls, self._rs = sticks
        self._last = PadState()  # a new uinput pad starts at rest
        self._nodes = list(joypad.nodes)
        joypad.set_on_rumble(rumble)

    def set(self, state: PadState):
        joy, last = self._joy, self._last
        if joy is None:
            return
        if state.buttons != last.buttons:
            joy.set_pressed_buttons(state.buttons)
        if (state.lt, state.rt) != (last.lt, last.rt):
            joy.set_triggers(state.lt, state.rt)
        if state.ls != last.ls:
            joy.set_stick(self._ls, *state.ls)
        if state.rs != last.rs:
            joy.set_stick(self._rs, *state.rs)
        self._last = state

    def nodes(self) -> list[str]:
        return list(self._nodes) if self._joy is not None else []

    def close(self):
        if self._joy is not None:
            self._joy.set_on_rumble(lambda low, high: None)
            self._joy = None  # inputtino destroys the uinput device with the object


def make_inputtino_pad(rumble: Callable[[int, int], None]) -> InputtinoPad:
    from inputtino import StickPosition, XBoxOneJoypad  # only in the image
    return InputtinoPad(XBoxOneJoypad(), rumble, (StickPosition.LS, StickPosition.RS))


# -- into the app container --

class Injector:
    """Plugs a virtual pad's nodes into a container and unplugs them (hotplug.py)."""

    def __init__(self, docker: Docker, stat=os.stat, sysfs: str = "/sys", timeout: float = EXEC_TIMEOUT):
        self.docker = docker
        self.stat = stat
        self.sysfs = sysfs
        self.timeout = timeout

    def _nodes(self, pad) -> list[tuple[str, int, int, str]]:
        """(node, major, minor, syspath without /sys) for each of the pad's nodes."""
        root = os.path.realpath(self.sysfs)
        out = []
        for node in pad.nodes():
            rdev = self.stat(node).st_rdev
            syspath = os.path.realpath(os.path.join(self.sysfs, "class", "input", os.path.basename(node)))
            if not syspath.startswith(root + "/"):
                raise PaddError(f"no sysfs entry for {node}")
            out.append((node, os.major(rdev), os.minor(rdev), syspath[len(root):]))
        return out

    def _run(self, container: str, cmd: str):
        code, output = self.docker.exec(container, ["/bin/sh", "-c", cmd], timeout=self.timeout)
        if code != 0:
            raise PaddError(f"{container}: `{cmd.split(' -m ')[0]}` failed (exit {code}): {output.strip()}")

    def inject(self, container: str, pad):
        nodes = self._nodes(pad)
        # A node name left from an earlier pad would make mknod fail on every
        # retry: cleared first, in its own exec so Wolf's plug command stays as is.
        for node, major, minor, syspath in nodes:
            stale = udev_events(node, major, minor, syspath, "remove")[0]
            self._run(container, clear_cmd(node, (major, minor), remove=stale))
        written, plugged = [], []
        try:
            # As Wolf: the hwdb files first, so libudev has the properties when
            # the "add" event arrives. Wolf writes one, for the event node (SDL
            # reads only that); we write one per node, because Chromium
            # (Electron apps such as VacuumTube) connects a pad only through
            # its js node and drops a node without ID_INPUT_JOYSTICK.
            for _node, major, minor, _ in nodes:
                self._run(container, hwdb_write_cmd(major, minor))
                written.append((major, minor))
            for node, major, minor, syspath in nodes:
                for event in udev_events(node, major, minor, syspath, "add"):
                    self._run(container, plug_cmd(event))
                plugged.append((node, major, minor, syspath))
        except Exception:
            # Half a pad is no pad: take back what went in, so the app does
            # not keep an event node without its js node (or the reverse).
            self._undo(container, plugged, written)
            raise

    def _undo(self, container: str, plugged, written):
        for node, major, minor, syspath in plugged:
            for event in udev_events(node, major, minor, syspath, "remove"):
                self._quietly(container, unplug_cmd(event))
        for major, minor in written:
            self._quietly(container, hwdb_remove_cmd(major, minor))

    def _quietly(self, container: str, cmd: str):
        try:
            self._run(container, cmd)
        except Exception as e:  # noqa: BLE001  the first error is the one to report
            log(f"undo in {container}: {e}")

    def announce(self, container: str, pad):
        """The "add" uevent again for each of the pad's nodes still in the
        container (see needs_second_add)."""
        for node, major, minor, syspath in self._nodes(pad):
            for event in udev_events(node, major, minor, syspath, "add"):
                self._run(container, announce_cmd(event))

    def remove(self, container: str, pad):
        try:
            for node, major, minor, syspath in self._nodes(pad):
                for event in udev_events(node, major, minor, syspath, "remove"):
                    self._run(container, unplug_cmd(event))
                self._run(container, hwdb_remove_cmd(major, minor))
        except DockerError as e:
            if e.status in (404, 409):  # gone or stopped: nothing left to unplug
                return
            raise


def needs_second_add(container: str) -> bool:
    """Whether a pad plugged into `container` gets its "add" uevent again
    SECOND_ADD_AFTER s later. Shells only (the TV's and each device's): the
    kiosk's gilrs lists the pads present, then starts its hotplug monitor on
    another thread, so a pad plugged while the shell starts (padd plugs it
    again within a second of a shell restart) lands in that gap and is never
    seen: the pad is dead on the home until the next replug. gilrs ignores an
    "add" for a node it already holds, so the repeat costs nothing when the
    first one was seen. Apps are plugged once they are in front, when their
    pad library is already listening."""
    return container.endswith("-shell")


class Backoff:
    """After a failed plug into a container, its pads are not made again for
    RETRY_AFTER s. The router retries on every pad event (hundreds a second)
    and every /front (once a second), and each try would start a plug job, make a uinput device and run docker
    exec. The router asks ready() before starting one."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._until: dict[str, float] = {}
        self._lock = threading.Lock()

    def failed(self, container: str):
        with self._lock:
            self._until[container] = self.clock() + RETRY_AFTER

    def ready(self, container: str) -> bool:
        with self._lock:
            until = self._until.get(container)
            if until is None:
                return True
            if self.clock() < until:
                return False
            del self._until[container]
            return True

    def check(self, container: str):
        if not self.ready(container):
            raise PaddError(f"{container}: plugging a pad failed, retrying shortly")


# -- remote pads: the server's control channel (M6a Task 9) --

def remote_key(device: str, pad: int) -> str:
    """The router real a remote pad is known by. Distinct from a device path, so
    a pad that reconnects is a new real and gets its state from scratch."""
    return f"remote:{device}:{pad}"


def rumble_target(router, container: str, player: int) -> tuple:
    """Where a virtual pad's rumble goes: ("remote", device, pad) back to a
    device's Moonlight, or ("local", player) to a physical pad. It follows the
    real pad that plays `player` there now (a device that joined the TV rumbles
    in its own hands, M6c); with none, a device's screen still means its device
    and anything else the local pad with that number."""
    owner = router.owner(container, player)
    if owner is not None and owner.startswith("remote:"):
        _, device, pad = owner.split(":")
        return "remote", device, int(pad)
    if owner is None:
        screen = router.screen_for(container)
        if screen is not None and screen != SCREEN_TV:
            return "remote", screen, player - 1  # Moonlight's pad N is player N + 1
    return "local", player


def _bounded(value, lo: int, hi: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return min(max(number, lo), hi)


def _remote_state(msg: dict) -> PadState:
    """Moonlight's controller state as a PadState. The sticks and triggers are
    clamped to inputtino's ranges: the server is ours, but a bad number must not
    raise inside a pad reader (inputtino would reject it)."""
    return PadState(buttons=sum(moonlight_buttons(_bounded(msg.get("buttons"), 0, 0xFFFFFFFF)).values()),
                    lt=_bounded(msg.get("lt"), 0, TRIGGER_MAX),
                    rt=_bounded(msg.get("rt"), 0, TRIGGER_MAX),
                    ls=(_bounded(msg.get("lx"), STICK_MIN, STICK_MAX),
                        _bounded(msg.get("ly"), STICK_MIN, STICK_MAX)),
                    rs=(_bounded(msg.get("rx"), STICK_MIN, STICK_MAX),
                        _bounded(msg.get("ry"), STICK_MIN, STICK_MAX)))


class Remote:
    """The Moonlight pads of remote devices (M6a Task 9).

    The server's control channel sends one datagram per Moonlight input packet:
    `arrive`, `state` and `leave` for one pad number. Each becomes a router real
    on the device's screen, so it is routed exactly like a physical pad: plugged
    into the app in front there, released when the pad leaves, and Guide goes
    Home on that screen. Moonlight pad N is player N + 1, so a client's pads keep
    the numbers its own Moonlight gave them. A keyboard's lone Escape arrives as
    `hold_start`, `hold_cancel` and `hold_home`, which the router runs as the hold
    of a lone Back (ADR 0033, amended): a device with no pad still goes Home.
    """

    def __init__(self, router, send: Callable[[dict], bool] | None = None):
        """send puts a datagram on the wire for the server (rumble); a Remote
        without one still routes the pads it is given."""
        self.router = router
        self.send = send or (lambda message: False)
        self._logged: set[str] = set()
        self._battery: dict[str, tuple[int | None, bool]] = {}  # real -> (percent, charging)
        self._family: dict[str, str] = {}  # real -> "xbox" | "playstation" | "nintendo"

    def battery(self, key: str) -> tuple[int | None, bool]:
        """The last battery a device's Moonlight reported for this pad."""
        return self._battery.get(key, (None, False))

    def family(self, key: str) -> str:
        """The family of a device's pad, from Moonlight's controller type when
        the server passes it (ADR 0046); a pad the server knew nothing about
        reads as Xbox."""
        return self._family.get(key, "xbox")

    def _remember_family(self, key: str, msg: dict):
        family = msg.get("family")
        if family in PAD_FAMILIES:
            self._family[key] = family

    def remote_message(self, msg: dict):
        op, device, pad = msg.get("op"), msg.get("device"), msg.get("pad")
        if (not isinstance(device, str) or not device or ":" in device):
            self._ignore(f"dropping a remote pad message without a usable device ({op!r})")
            return
        if op in KEY_HOLD_OPS:
            # A keyboard has no pad: the router shows the same pill and goes Home
            # the same way a lone Back on this device's pad does.
            self.router.key_hold(device, op)
            return
        if (not isinstance(pad, int) or isinstance(pad, bool)
                or not 0 <= pad <= MAX_REMOTE_PAD):
            self._ignore(f"dropping a remote pad message without a usable pad ({op!r})")
            return
        key = remote_key(device, pad)
        if op == "arrive":
            self._remember_family(key, msg)
            self.router.real_added(key, screen=device, player=pad + 1)
        elif op == "state":
            # Older Moonlight clients send no arrival: a pad's first state adds it.
            self._remember_family(key, msg)
            self.router.real_added(key, screen=device, player=pad + 1)
            self.router.update(key, _remote_state(msg))
        elif op == "leave":
            self._battery.pop(key, None)
            self._family.pop(key, None)
            self.router.real_removed(key)
        elif op == "battery":
            # Moonlight's CONTROLLER_BATTERY, for the controller indicator. The
            # server sends it only for a pad that arrived; percent None when
            # the client does not know it.
            percent = msg.get("percent")
            if not isinstance(percent, int) or isinstance(percent, bool):
                percent = None
            else:
                percent = min(max(percent, 0), 100)
            self._battery[key] = (percent, msg.get("charging") is True)
        else:
            self._ignore(f"dropping a remote pad message with an unknown op {op!r}")

    def rumble(self, device: str, pad: int, low: int, high: int):
        """inputtino's rumble callback for a remote pad: back to the device, whose
        Moonlight client plays it on the controller in the person's hands."""
        self.send({"op": "rumble", "device": device, "pad": pad,
                   "low": _bounded(low, 0, 0xFFFF), "high": _bounded(high, 0, 0xFFFF)})

    def _ignore(self, message: str):
        """Logs once per message: a server sending the same unusable datagram
        every frame must not fill the log."""
        if message not in self._logged:
            self._logged.add(message)
            log(message)


def post_json(url: str, body: dict, timeout: float = 2.0) -> bool:
    """One JSON POST, for a notice. Never raises: the action the notice belongs
    to has already happened, and a slow runner must not matter."""
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
        return True
    except OSError:
        return False


class Notices:
    """Where a hold's progress goes (ADR 0033).

    One worker thread and a bounded queue, because the router calls hold() under
    its lock on a pad's reader thread. While the pad's screen is joined to
    another, the person sees that other screen: the stream that shows it is told
    directly (one start, one cancel, animated there). Otherwise the screen's own
    overlay gets it through the runner. A helper screen that has no such route
    is left out: a notice may be lost, never waited for."""

    def __init__(self, runner_url: str, post=post_json):
        self.runner = runner_url.rstrip("/")
        self.post = post
        self.link = None  # the RemoteLink, once padd bound its socket
        self._queue: queue.Queue = queue.Queue(maxsize=8)
        self._failing: str | None = None
        threading.Thread(target=self._work, name="notices", daemon=True).start()

    def hold(self, player: int | None, screen: str, label: str, down: bool):
        """The router's on_hold: queue it, never block the pad. `player` is None
        for a keyboard's hold, which has no pad."""
        try:
            self._queue.put_nowait((screen, label, down))
        except queue.Full:
            pass  # a notice is a courtesy; the newest one matters least

    def _work(self):
        while True:
            screen, label, down = self._queue.get()
            try:
                self._send(screen, label, down)
            except Exception as e:  # noqa: BLE001  never end the worker
                self._log_failure(f"hold notice: {e}")

    def _send(self, screen: str, label: str, down: bool):
        # A joined device sees another screen's picture: its own stream draws
        # the pill, and the server's drawer animates it from these two messages.
        if label == "Leave" and DEVICE_RE.fullmatch(screen) and self.link is not None:
            self.link.send({"op": "hold", "device": screen, "down": down,
                            "seconds": LONG_HOLD})
            return
        notice = ({"op": "progress", "label": label, "seconds": LONG_HOLD} if down
                  else {"op": "cancel"})
        path = "/notify" if screen == SCREEN_TV else f"/screens/{screen}/notify"
        if not self.post(self.runner + path, notice):
            self._log_failure(f"hold notice to {self.runner + path} failed")

    def _log_failure(self, message: str):
        """A failing runner during one hold must not write a line per gesture."""
        if self._failing != message:
            self._failing = message
            log(message)


def screen_inputs(router, pad_battery: Callable[[str], tuple[int | None, bool]],
                  host_kinds: list[str],
                  pad_address: Callable[[str], str | None] = lambda path: None,
                  pad_family: Callable[[str], str] = lambda path: "xbox",
                  ) -> dict[str, list[dict]]:
    """Each screen's inputs now, for its controller indicator: every pad where
    it plays (a joined device's pad on the screen it joined, as the player it
    plays as) and the host's keyboards, remotes and mice on the screen they
    type into (the TV's, or the one it joined). A host pad's Bluetooth
    address goes along when known, for the runner's BlueZ battery; the runner
    drops it before any page sees it. A pad's face-button family goes along for
    the shell's labels (ADR 0046)."""
    screens: dict[str, list[dict]] = {}
    for path, screen, player in sorted(router.players(), key=lambda p: (p[1], p[2], p[0])):
        percent, charging = pad_battery(path)
        entry = {"kind": "pad", "player": player, "battery": percent, "charging": charging,
                 "family": pad_family(path)}
        address = pad_address(path)
        if address:
            entry["address"] = address
        screens.setdefault(screen, []).append(entry)
    if host_kinds:
        target = router.input_screen("tv")
        for kind in host_kinds:
            screens.setdefault(target, []).append(
                {"kind": kind, "player": None, "battery": None, "charging": False})
    return screens


class Inputs:
    """Posts which inputs play where to the runner (POST /inputs): the host's
    own counts, so the TV's home can say when nothing can drive it (ADR 0038
    amendment), and each screen's inputs for its controller indicator.

    A change goes at once, so a home shows a pad within a second. The same
    body goes again every 30 s: a restarted runner keeps none. A failure is
    logged once per streak and never ends the caller's loop."""

    def __init__(self, runner_url: str, post=post_json, clock=time.monotonic):
        self.url = runner_url.rstrip("/") + "/inputs"
        self.post = post
        self.clock = clock
        self._sent: dict | None = None
        self._at: float | None = None
        self._failing = False

    def update(self, pads: int, keys: int, screens: dict[str, list[dict]] | None = None):
        now = self.clock()
        body = {"pads": pads, "keys": keys, "screens": screens or {}}
        if body == self._sent and self._at is not None and now - self._at < INPUTS_REPEAT:
            return
        try:
            ok = self.post(self.url, body)
        except Exception:  # noqa: BLE001  a post must never end padd
            ok = False
        if ok:
            # Only a body the runner took counts as sent: a refused first post
            # (the runner still starting) is retried on the next 1 s pass.
            self._sent, self._at = body, now
        if not ok and not self._failing:
            log(f"inputs: {self.url} did not take it")
        self._failing = not ok


def socket_dir(env=os.environ) -> str:
    """Where the server's and padd's sockets live (PADD_SOCKET_DIR, the same
    variable on both sides; the tests point it at a temporary directory)."""
    return env.get("PADD_SOCKET_DIR") or DEFAULT_SOCKET_DIR


def bind_datagram(path: str):
    """A datagram socket bound at `path`, made fresh: the directory is created if
    missing (one side may start first) and a stale socket file, left by a
    restart, is unlinked first or bind would fail for ever with EADDRINUSE."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(path)
    return sock


class RemoteLink:
    """padd's end of the sockets it shares with the server's control channel:
    remote.sock receives the pads (padd binds it), server.sock carries rumble
    back (the server binds it). One thread reads, and a missing peer only costs
    the datagrams sent meanwhile, so either side can restart alone."""

    def __init__(self, router, directory: str | None = None):
        self.dir = directory or socket_dir()
        self.server = os.path.join(self.dir, SERVER_SOCKET)
        self.remote = Remote(router, self.send)
        self.receive = bind_datagram(os.path.join(self.dir, REMOTE_SOCKET))
        self.receive.settimeout(0.2)  # so close() does not wait for a datagram
        self.sending = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self._missing: str | None = None
        self._stopped = threading.Event()

    def send(self, message: dict) -> bool:
        try:
            self.sending.sendto(json.dumps(message).encode(), self.server)
        except OSError as e:  # the server is not up yet, or went away
            if self._missing != str(e):
                self._missing = str(e)
                log(f"control channel: cannot reach {self.server} ({e}): "
                    "remote pad rumble is dropped until it appears")
            return False
        if self._missing is not None:
            self._missing = None
            log(f"control channel: {self.server} is back")
        return True

    def serve(self):
        while not self._stopped.is_set():
            try:
                data = self.receive.recv(MAX_DATAGRAM)
            except socket.timeout:
                continue
            except OSError:  # closed by close()
                break
            try:
                message = json.loads(data)
            except ValueError:
                self.remote._ignore("control channel: dropping a datagram that is not JSON")
                continue
            if not isinstance(message, dict):
                continue
            try:
                self.remote.remote_message(message)
            except Exception as e:  # noqa: BLE001  a pad must not end the link
                self.remote._ignore(f"control channel: {message.get('op')!r} failed: {e!r}")

    def start(self):
        threading.Thread(target=self.serve, name="remote pads", daemon=True).start()

    def close(self):
        self._stopped.set()
        for sock in (self.receive, self.sending):
            try:
                sock.close()
            except OSError:
                pass


# -- the runner side --

def go_home(screen: str, url: str = "http://runner:8980"):
    """Guide: ask the runner to bring the shell in front. Never raises: a
    runner that is down must not take a pad reader with it.

    A remote device's screen is its own (the runner's /screens API), so the
    bare /home (the TV) is only right for the TV.
    """
    path = "/home" if screen == SCREEN_TV else f"/screens/{screen}/home"
    req = urllib.request.Request(url.rstrip("/") + path, data=b"", method="POST")
    try:
        with urllib.request.urlopen(req, timeout=GO_HOME_TIMEOUT) as resp:
            resp.read()
    except Exception as e:  # noqa: BLE001
        log(f"home on {screen} failed: {e!r}")


class Fronts:
    """Pads are tracked by container name, but a name can outlive its
    container: recreated (the runner's remove failed before /forget, the
    compose shell recreated) or restarted. Either way the app has a fresh
    /dev and padd's pads for that name are stale. On /front the container's
    Id and start time are compared with the ones seen before; a change
    forgets the name first, so its pads are plugged in again."""

    def __init__(self, router, inspect: Callable[[str], dict | None] | None):
        self.router = router
        self.inspect = inspect
        self._seen: dict[str, tuple] = {}
        self._lock = threading.Lock()

    def _identity(self, container: str):
        """(Id, StartedAt); None when the container is gone; ... when unknown."""
        try:
            info = self.inspect(container)
        except Exception as e:  # noqa: BLE001  route anyway, keep what we know
            log(f"inspect {container}: {e}")
            return ...
        if info is None:
            return None
        return info.get("Id"), (info.get("State") or {}).get("StartedAt")

    def front(self, screen: str, container: str, gesture: str, pads: str = "all"):
        if self.inspect is not None:
            identity = self._identity(container)
            if identity is not ...:
                with self._lock:
                    old = self._seen.get(container)
                    if identity is None:
                        self._seen.pop(container, None)
                    else:
                        self._seen[container] = identity
                if old is not None and old != identity:
                    log(f"{container} was recreated or restarted: its pads are plugged in again")
                    self._forget(container)
        self.router.set_front(screen, container, gesture, pads)

    def forget(self, container: str):
        with self._lock:
            self._seen.pop(container, None)
        self._forget(container)

    def _forget(self, container: str):
        try:
            self.router.forget(container)
        except Exception as e:  # noqa: BLE001  the pads are gone from padd either way
            log(f"forget {container}: {e}")


def make_api(router, host: str, port: int,
             inspect: Callable[[str], dict | None] | None = None) -> ThreadingHTTPServer:
    fronts = Fronts(router, inspect)

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code: int, body: dict):
            data = json.dumps(body).encode()
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True  # the client left: nobody to answer

        def body(self, usage: str) -> dict | None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 <= length <= MAX_BODY:  # -1 would read until the client closes
                    raise ValueError("bad Content-Length")
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("not an object")
                return body
            except ValueError:
                self.reply(400, {"error": f"expected {usage}"})
                return None

        def do_GET(self):
            if self.path == "/voice":
                # The voice service types where the remote's own keys go, which
                # is the TV's input screen: the device the TV shows, or "tv".
                return self.reply(200, {"screen": router.input_screen("tv")})
            self.reply(404, {"error": "not found"})

        def do_POST(self):
            if self.path == "/front":
                usage = '{"screen", "container", "gesture": "short" | "long", "pads"?: "all" | "one"}'
                body = self.body(usage)
                if body is None:
                    return
                screen, container, gesture = (body.get(k) for k in ("screen", "container", "gesture"))
                pads = body.get("pads", "all")
                if (not all(isinstance(v, str) and v for v in (screen, container))
                        or gesture not in GESTURES or pads not in PADS_MODES):
                    return self.reply(400, {"error": f"expected {usage}"})
                fronts.front(screen, container, gesture, pads)
                return self.reply(200, {"front": container})
            if self.path == "/forget":
                body = self.body('{"container"}')
                if body is None:
                    return
                container = body.get("container")
                if not isinstance(container, str) or not container:
                    return self.reply(400, {"error": 'expected {"container"}'})
                fronts.forget(container)
                return self.reply(200, {"forgot": container})
            if self.path == "/joins":
                # M6c: the runner's whole join map, a device -> "tv" (it joined
                # the TV) and "tv" -> a device (the TV shows it).
                usage = '{"joins": {"<device>": "tv", "tv": "<device>"}}'
                body = self.body(usage)
                if body is None:
                    return
                joins = body.get("joins")
                if not isinstance(joins, dict) or not all(
                        isinstance(k, str) and isinstance(v, str) for k, v in joins.items()):
                    return self.reply(400, {"error": f"expected {usage}"})
                router.set_joins(joins)
                return self.reply(200, {"joins": joins})
            self.reply(404, {"error": "not found"})

        def log_message(self, fmt, *args):
            log(f"api: {self.command} {self.path.split('?')[0]}")

    return ThreadingHTTPServer((host, port), Handler)


def install_fake_udev(src: str, tools_dir: str):
    """Puts Wolf's fake-udev into the couchdogs-tools volume that every app
    container mounts read-only. Copy then rename, so an app never runs a
    half-written file."""
    tmp = os.path.join(tools_dir, ".fake-udev.tmp")
    shutil.copyfile(src, tmp)
    os.chmod(tmp, 0o755)
    os.replace(tmp, os.path.join(tools_dir, "fake-udev"))


def _every(seconds: float, what: str, fn):
    def loop():
        while True:
            time.sleep(seconds)
            try:
                fn()
            except Exception:  # noqa: BLE001  these loops keep the pads alive
                log(f"{what} failed:\n" + traceback.format_exc().rstrip())
    threading.Thread(target=loop, name=what, daemon=True).start()


_stopping = threading.Event()


def _stop(router):
    """SIGTERM (docker stop, a rollout): tell every container its pads are
    gone before they die with padd. On a thread: the signal lands on the
    main thread, which may hold the router lock (an API call)."""
    if _stopping.is_set():
        return
    _stopping.set()

    def run():
        try:
            router.shutdown()
            log("stop: pads unplugged from every container")
        except Exception as e:  # noqa: BLE001
            log(f"stop: {e}")
        os._exit(0)
    threading.Thread(target=run, daemon=True).start()


def main():
    env = os.environ
    try:
        install_fake_udev(env.get("FAKE_UDEV_SRC", "/usr/local/bin/fake-udev"),
                          env.get("TOOLS_DIR", "/opt/couchdogs-tools"))
    except OSError as e:
        log(f"cannot install fake-udev ({e}): apps will not see pads appear")
    docker = Docker()
    injector = Injector(docker)
    backoff = Backoff()
    pads: Pads | None = None

    def rumble(container: str, player: int, low: int, high: int):
        # Asked at rumble time: a pad can join the TV or leave it after its
        # virtual pad was made.
        target = rumble_target(router, container, player)
        if target[0] == "remote":
            if link is not None:
                link.remote.rumble(target[1], target[2], low, high)
        else:
            pads.rumble(target[1], low, high)

    def make_pad(container: str, player: int):
        backoff.check(container)
        return make_inputtino_pad(lambda low, high: rumble(container, player, low, high))

    def announce_later(container: str, pad):
        time.sleep(SECOND_ADD_AFTER)
        try:
            injector.announce(container, pad)
        except Exception as e:  # noqa: BLE001  the pad is gone or the shell restarted: a new plug follows
            log(f"second add in {container}: {e}")

    def inject(container: str, pad):
        try:
            injector.inject(container, pad)
        except Exception:
            backoff.failed(container)
            raise
        if needs_second_add(container):
            threading.Thread(target=announce_later, args=(container, pad),
                             name="second-add", daemon=True).start()

    # Plugs run on their own threads (router.py says why); their errors are
    # logged rate-limited like the readers' own.
    notices = Notices(env.get("RUNNER_URL") or "http://runner:8980")
    router = Router(make_pad, inject, injector.remove,
                    functools.partial(go_home, url=env.get("RUNNER_URL") or "http://runner:8980"),
                    on_error=lambda message: pads._error(f"pad plug: {message}"),
                    may_plug=backoff.ready,
                    on_plugged=lambda player, container, took:
                        log(f"pad for player {player} plugged into {container} in {took * 1000:.0f} ms"),
                    on_guide=lambda player, message: log(f"pad player {player}: {message}"),
                    on_hold=notices.hold,
                    on_overflow=lambda screen:
                        log(f"more pads than players on {screen}: sharing player {MAX_PLAYERS}"))
    pads = Pads(router, sdl_db=load_sdl_db(env.get("PADD_SDL_DB") or "/app/gamecontrollerdb.txt"),
                tv=tv_on(env))
    if not pads.tv:
        log("no TV: pads plugged into this host are ignored (remote devices only)")
    # The server's remote pads (M6a Task 9). A screen whose front is not the TV's
    # is a remote device's: its pads come from the control channel, so their
    # rumble goes back to that device instead of to a local pad with the same
    # player number. A socket that cannot be bound costs remote devices their
    # pads, never the TV's.
    try:
        link = RemoteLink(router)
        notices.link = link
        link.start()
        log(f"control channel: remote pads on {os.path.join(link.dir, REMOTE_SOCKET)}")
    except OSError as e:
        link = None
        log(f"control channel: cannot bind the remote pad socket ({e}): remote devices get no pads")
    # Keyboards, mice and remotes on the host (ADR 0038 part 1): into the
    # TV's input daemon, beside the pads on the same scan.
    volume = Volume(env.get("RUNNER_URL") or "http://runner:8980", post_json)
    voice_url = env.get("VOICE_URL") or "http://voice:8995"
    keys = Peripherals(router, is_physical=is_physical, tv=pads.tv, volume=volume.change,
                       voice_press=lambda address: voice_press(voice_url, address))
    # Every home shows its inputs; without a controller nothing can drive the
    # TV, and its home says so. Its own thread, because a slow runner must not
    # hold the pad scan.
    inputs = Inputs(env.get("RUNNER_URL") or "http://runner:8980", post_json)

    def pad_battery(path: str) -> tuple[int | None, bool]:
        if path.startswith("remote:"):
            return link.remote.battery(path) if link is not None else (None, False)
        return pads.battery(path)

    def pad_address(path: str) -> str | None:
        return None if path.startswith("remote:") else pads.address(path)

    def pad_family_of(path: str) -> str:
        if path.startswith("remote:"):
            return link.remote.family(path) if link is not None else "xbox"
        return pads.family(path)

    def scan():
        pads.scan()
        keys.scan()

    def post_inputs():
        inputs.update(pads.count(), keys.count(), screen_inputs(router, pad_battery, keys.kinds(),
                                                                 pad_address, pad_family_of))

    signal.signal(signal.SIGTERM, lambda signum, frame: _stop(router))
    scan()
    _every(SCAN_EVERY, "scan", scan)
    _every(INPUTS_EVERY, "inputs", post_inputs)
    _every(TICK_EVERY, "tick", router.tick)
    port = int(env.get("PADD_PORT", "8990"))
    log(f"api: listening on 0.0.0.0:{port}")
    make_api(router, "0.0.0.0", port, inspect=docker.inspect).serve_forever()


if __name__ == "__main__":
    main()
