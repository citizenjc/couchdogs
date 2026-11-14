"""Reading a real pad with SDL's layout for it (ADR 0014).

Pads do not agree on which evdev code is which button: xpad puts Back and
Start on BTN_SELECT/BTN_START, an Xbox pad over Bluetooth through
hid-generic puts them on 0x136/0x137 (xpad's LB/RB) and Guide on KEY_MENU.
SDL's community keeps a mapping per pad in SDL_GameControllerDB
(https://github.com/mdqinc/SDL_GameControllerDB, zlib licence; the padd
image fetches gamecontrollerdb.txt at a pinned commit). This module reads
that file (Linux entries only) and turns a pad's mapping into padd's
PadState, inputtino's Xbox pad terms.

A mapping names SDL joystick inputs (bN buttons, aN axes, hN.M hat bits),
numbered the way SDL's Linux joystick driver numbers an evdev device
(src/joystick/linux/SDL_sysjoystick.c, ConfigJoystick): buttons are the
device's key codes from BTN_JOYSTICK up to KEY_MAX in order, then those
below BTN_JOYSTICK; axes are its abs codes in order without the hats
(ABS_HAT0X..ABS_HAT3Y); hats are the HATnX/HATnY pairs the device has,
counted in order. The GUID is SDL's Linux one (bus, vendor, product,
version as little-endian u16s, each followed by a zero u16). How inputs
turn into outputs (half axes, inversion, thresholds) follows SDL's
SDL_gamecontroller.c.

Pure Python, no evdev: the tests use fakes. Reading uses the kernel's state
(active keys, absinfo values) like padd.read_state, so missed events heal.
"""
import re
from dataclasses import dataclass

from router import (A, B, BACK, DPAD_DOWN, DPAD_LEFT, DPAD_RIGHT, DPAD_UP, HOME, LEFT_BUTTON,
                    LEFT_STICK, RIGHT_BUTTON, RIGHT_STICK, START, X, Y, PadState)

BTN_JOYSTICK = 0x120
KEY_MAX = 0x2FF
ABS_MAX = 0x3F
ABS_HAT0X, ABS_HAT3Y = 0x10, 0x17
STICK_MIN, STICK_MAX = -32768, 32767  # inputtino's stick range
TRIGGER_MAX = 255                     # inputtino's trigger range

BUTTON_TARGETS = {
    "a": A, "b": B, "x": X, "y": Y, "back": BACK, "start": START, "guide": HOME,
    "leftshoulder": LEFT_BUTTON, "rightshoulder": RIGHT_BUTTON,
    "leftstick": LEFT_STICK, "rightstick": RIGHT_STICK,
    "dpup": DPAD_UP, "dpdown": DPAD_DOWN, "dpleft": DPAD_LEFT, "dpright": DPAD_RIGHT,
}
TRIGGER_TARGETS = ("lefttrigger", "righttrigger")
STICK_TARGETS = ("leftx", "lefty", "rightx", "righty")

_SOURCE = re.compile(r"^([+-]?)(?:b(\d+)|a(\d+)|h(\d+)\.(\d+))(~?)$")
_HAT_BITS = {1: (1, -1), 2: (0, 1), 4: (1, 1), 8: (0, -1)}  # bit: (0 = x / 1 = y, direction)


def guid(bustype: int, vendor: int, product: int, version: int) -> str:
    """SDL's Linux joystick GUID for an evdev device, as in the DB."""
    words = (bustype, 0, vendor, 0, product, 0, version, 0)
    return "".join(f"{w & 0xFF:02x}{(w >> 8) & 0xFF:02x}" for w in words)


def parse(text: str) -> dict[str, str]:
    """GUID -> mapping line, Linux entries only. A later line wins, as in SDL."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        fields = [f.strip() for f in line.split(",")]
        if (len(fields) < 3 or "platform:Linux" not in fields
                or not re.fullmatch(r"[0-9a-fA-F]{32}", fields[0])):
            continue
        out[fields[0].lower()] = line
    return out


def load(path: str) -> dict[str, str]:
    """parse() of a gamecontrollerdb.txt. Raises OSError or UnicodeDecodeError."""
    with open(path, encoding="utf-8") as f:
        return parse(f.read())


def _without_crc(g: str) -> str:
    return g[:4] + "0000" + g[8:]


def find(db: dict[str, str], device_guid: str) -> str | None:
    """The mapping line for a device GUID: exact; then the DB's GUIDs with
    their name CRC (bytes 2..3) zeroed; then the same with version 0 (SDL's
    own fallback); then the same bus, vendor and product with any version."""
    g = device_guid.lower()
    if g in db:
        return db[g]
    plain = {}
    for key, line in db.items():
        plain.setdefault(_without_crc(key), line)
    if g in plain:
        return plain[g]
    no_version = g[:24] + "0000" + g[28:]
    if no_version in plain:
        return plain[no_version]
    for key, line in plain.items():
        if key[:24] == g[:24] and key[28:] == g[28:]:
            return line
    return None


@dataclass(frozen=True)
class _Source:
    kind: str           # "b", "a" or "h"
    code: int           # evdev code (key or abs); for a hat its X axis
    bit: int = 0        # hat bit
    lo: float = -1.0    # axis input range in -1..1, swapped when inverted
    hi: float = 1.0


@dataclass(frozen=True)
class _Bind:
    source: _Source
    target: str
    half: str = ""      # "+" / "-" for a half output, "" for the full range


def _hat_codes(axes: list[int]) -> list[tuple[int, int]]:
    """(HATnX, HATnY) per hat the device has, in SDL's order."""
    present = set(axes)
    return [(code, code + 1) for code in range(ABS_HAT0X, ABS_HAT3Y + 1, 2)
            if code in present or code + 1 in present]


def _source(text: str, buttons: list[int], axes: list[int], hats: list[tuple[int, int]]) -> _Source | None:
    m = _SOURCE.match(text)
    if not m:
        return None
    half, b, a, h, bit, inverted = m.groups()
    if b is not None:
        i = int(b)
        return _Source("b", buttons[i]) if i < len(buttons) and not half and not inverted else None
    if a is not None:
        i = int(a)
        if i >= len(axes):
            return None
        lo, hi = {"+": (0.0, 1.0), "-": (0.0, -1.0), "": (-1.0, 1.0)}[half]
        if inverted:
            lo, hi = hi, lo
        return _Source("a", axes[i], lo=lo, hi=hi)
    i, hat_bit = int(h), int(bit)
    if i >= len(hats) or hat_bit not in _HAT_BITS:
        return None
    return _Source("h", hats[i][0], bit=hat_bit)


class Mapping:
    """A pad's SDL mapping, compiled for the device's own codes."""

    def __init__(self, name: str, binds: list[_Bind]):
        self.name = name
        self.binds = binds

    def guide_keys(self) -> set[int]:
        """The device's key codes bound to Guide (padd logs them raw)."""
        return {b.source.code for b in self.binds if b.target == "guide" and b.source.kind == "b"}

    def read(self, device) -> PadState:
        pressed = set(device.active_keys())
        cache: dict[int, float] = {}

        def axis(code: int) -> float:
            """The axis in -1..1 over its absinfo range."""
            if code not in cache:
                info = device.absinfo(code)
                if info.max <= info.min:
                    cache[code] = 0.0
                else:
                    v = min(max(info.value, info.min), info.max)
                    cache[code] = 2.0 * (v - info.min) / (info.max - info.min) - 1.0
            return cache[code]

        def level(src: _Source) -> float | None:
            """Where the input is in its range, 0..1; None when outside it
            (a half axis on its other side)."""
            if src.kind == "b":
                return 1.0 if src.code in pressed else 0.0
            if src.kind == "h":
                which, direction = _HAT_BITS[src.bit]
                return 1.0 if round(axis(src.code + which)) == direction else 0.0
            p = (axis(src.code) - src.lo) / (src.hi - src.lo)
            return p if -1e-9 <= p <= 1 + 1e-9 else None

        buttons = 0
        triggers = {t: 0 for t in TRIGGER_TARGETS}
        sticks = {t: 0 for t in STICK_TARGETS}
        for bind in self.binds:
            try:
                p = level(bind.source)
            except (KeyError, OSError):  # an axis the device stopped reporting
                continue
            if p is None:
                continue
            p = min(max(p, 0.0), 1.0)
            if bind.target in BUTTON_TARGETS:
                if p >= 0.5:  # SDL: an axis counts as pressed past half its range
                    buttons |= BUTTON_TARGETS[bind.target]
            elif bind.target in TRIGGER_TARGETS:
                triggers[bind.target] = max(triggers[bind.target], round(p * TRIGGER_MAX))
            # Sticks truncate towards zero as SDL does, so a centred axis
            # reads 0 whichever way it is inverted.
            elif bind.half == "+":
                sticks[bind.target] += int(p * STICK_MAX)
            elif bind.half == "-":
                sticks[bind.target] += int(-p * -STICK_MIN)
            else:
                s = 2 * p - 1
                sticks[bind.target] += int(s * (-STICK_MIN if s < 0 else STICK_MAX))

        def clamp(v: int) -> int:
            return min(max(v, STICK_MIN), STICK_MAX)

        # SDL's y axes are down-positive, PadState's up-positive (inputtino writes ABS_Y = -y).
        return PadState(buttons=buttons, lt=triggers["lefttrigger"], rt=triggers["righttrigger"],
                        ls=(clamp(sticks["leftx"]), clamp(-sticks["lefty"])),
                        rs=(clamp(sticks["rightx"]), clamp(-sticks["righty"])))


def compile_mapping(line: str, keys, axes) -> Mapping:
    """A mapping line compiled against a device's key and abs codes.
    Unknown targets (misc1, paddles, touchpad) and inputs the device does
    not have are left out."""
    keys = sorted(set(keys))
    buttons = [k for k in keys if BTN_JOYSTICK <= k < KEY_MAX] + [k for k in keys if k < BTN_JOYSTICK]
    abs_codes = sorted(set(axes))
    plain_axes = [a for a in abs_codes if a < ABS_MAX and not ABS_HAT0X <= a <= ABS_HAT3Y]
    hats = _hat_codes(abs_codes)
    fields = line.split(",")
    binds = []
    for field in fields[2:]:
        target, sep, source_text = field.partition(":")
        if not sep:
            continue
        half = target[0] if target[:1] in ("+", "-") else ""
        target = target[len(half):]
        if target in TRIGGER_TARGETS or target in BUTTON_TARGETS:
            half = ""  # a half output only means something for a stick axis
        elif target not in STICK_TARGETS:
            continue
        source = _source(source_text.strip(), buttons, plain_axes, hats)
        if source is not None:
            binds.append(_Bind(source, target, half))
    return Mapping(fields[1] if len(fields) > 1 else "?", binds)


def for_device(db: dict[str, str], info, keys, axes) -> Mapping | None:
    """The compiled mapping for a device (evdev's DeviceInfo: bustype,
    vendor, product, version), or None when the DB has no entry for it."""
    line = find(db, guid(info.bustype, info.vendor, info.product, info.version))
    return None if line is None else compile_mapping(line, keys, axes)
