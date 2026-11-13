#!/usr/bin/env python3
"""Couchdogs pad bridge (direct mode, ADR 0008).

Reads the TV's Bluetooth pads with SDL, the way Moonlight did, and sends
them to Wolf as Moonlight controller packets through `sessions/input`. Wolf
then gives the app the same virtual Xbox pad as with Moonlight.

Every pad is announced as an Xbox pad whatever it really is: the emulator
mappings in the overlays are made for Wolf's virtual Xbox pad. Rumble is not
passed back (Wolf has no client to send it to).

Usage: padbridge.py <session_id>. Exits non-zero when Wolf stops taking
input (session gone), so the supervisor starts a new cycle.
"""
import ctypes
import os
import struct
import sys
from dataclasses import dataclass
from typing import Callable

import wolfapi

MAX_PADS = 16  # Moonlight's mask is a short

# SDL_GameControllerButton
(SDL_A, SDL_B, SDL_X, SDL_Y, SDL_BACK, SDL_GUIDE, SDL_START, SDL_LEFTSTICK, SDL_RIGHTSTICK,
 SDL_LEFTSHOULDER, SDL_RIGHTSHOULDER, SDL_DPAD_UP, SDL_DPAD_DOWN, SDL_DPAD_LEFT, SDL_DPAD_RIGHT,
 SDL_MISC1, SDL_PADDLE1, SDL_PADDLE2, SDL_PADDLE3, SDL_PADDLE4, SDL_TOUCHPAD) = range(21)
# SDL_GameControllerAxis
SDL_LEFTX, SDL_LEFTY, SDL_RIGHTX, SDL_RIGHTY, SDL_TRIGGERLEFT, SDL_TRIGGERRIGHT = range(6)

# Moonlight button flags (moonlight-common-c, also Wolf's CONTROLLER_BTN).
BUTTONS = {
    SDL_A: 0x1000, SDL_B: 0x2000, SDL_X: 0x4000, SDL_Y: 0x8000,
    SDL_BACK: 0x0020, SDL_GUIDE: 0x0400, SDL_START: 0x0010,
    SDL_LEFTSTICK: 0x0040, SDL_RIGHTSTICK: 0x0080,
    SDL_LEFTSHOULDER: 0x0100, SDL_RIGHTSHOULDER: 0x0200,
    SDL_DPAD_UP: 0x0001, SDL_DPAD_DOWN: 0x0002, SDL_DPAD_LEFT: 0x0004, SDL_DPAD_RIGHT: 0x0008,
    SDL_MISC1: 0x200000, SDL_PADDLE1: 0x010000, SDL_PADDLE2: 0x020000,
    SDL_PADDLE3: 0x040000, SDL_PADDLE4: 0x080000, SDL_TOUCHPAD: 0x100000,
}
ALL_BUTTONS = 0
for _flag in BUTTONS.values():
    ALL_BUTTONS |= _flag

INPUT_DATA = 0x0206
CONTROLLER_ARRIVAL = 0x55000004
CONTROLLER_MULTI = 0x0C
XBOX = 0x01
ANALOG_TRIGGERS, RUMBLE = 0x01, 0x02


class BridgeError(Exception):
    pass


@dataclass(frozen=True)
class PadState:
    buttons: int = 0
    lt: int = 0
    rt: int = 0
    lx: int = 0
    ly: int = 0
    rx: int = 0
    ry: int = 0


def _packet(kind: int, body: bytes) -> bytes:
    # Wolf only reads the input type; the sizes follow Moonlight's layout.
    return struct.pack("<HHIi", INPUT_DATA, 8 + len(body), 4 + len(body), kind) + body


def arrival_packet(number: int) -> bytes:
    return _packet(CONTROLLER_ARRIVAL, struct.pack("<BBBI", number, XBOX, ANALOG_TRIGGERS | RUMBLE, ALL_BUTTONS))


def multi_packet(number: int, mask: int, s: PadState) -> bytes:
    # Header/mid/tail constants as moonlight-common-c sends them.
    return _packet(CONTROLLER_MULTI, struct.pack(
        "<hhhhHBBhhhhhhh", 0x1A, number, mask, 0x14, s.buttons & 0xFFFF, s.lt, s.rt,
        s.lx, s.ly, s.rx, s.ry, 0x9C, s.buttons >> 16, 0x55))


def _flip(v: int) -> int:
    # SDL's Y grows downwards, Moonlight's upwards; -(-32768) does not fit a short.
    return -max(v, -32767)


def state_from_sdl(button: Callable[[int], bool], axis: Callable[[int], int]) -> PadState:
    flags = 0
    for b, flag in BUTTONS.items():
        if button(b):
            flags |= flag
    trig = lambda a: max(axis(a), 0) * 255 // 32767  # noqa: E731
    return PadState(flags, trig(SDL_TRIGGERLEFT), trig(SDL_TRIGGERRIGHT),
                    axis(SDL_LEFTX), _flip(axis(SDL_LEFTY)), axis(SDL_RIGHTX), _flip(axis(SDL_RIGHTY)))


class Slots:
    """Moonlight controller numbers for SDL instance ids, lowest free first."""

    def __init__(self):
        self.by_id: dict[int, int] = {}

    @property
    def mask(self) -> int:
        m = 0
        for n in self.by_id.values():
            m |= 1 << n
        return m

    def take(self, instance: int) -> int | None:
        used = set(self.by_id.values())
        free = [n for n in range(MAX_PADS) if n not in used]
        if not free:
            return None
        self.by_id[instance] = free[0]
        return free[0]

    def release(self, instance: int) -> int | None:
        return self.by_id.pop(instance, None)


class Bridge:
    """Pad events in, Moonlight packets out; no SDL here, so it can be tested."""

    def __init__(self, session: str, send: Callable[[str, bytes], None]):
        self.session, self.send = session, send
        self.slots = Slots()
        self.last: dict[int, PadState | None] = {}

    def added(self, instance: int) -> None:
        number = self.slots.take(instance)
        if number is None:
            log(f"pad {instance}: no free slot, ignored")
            return
        self.last[instance] = None
        self.send(self.session, arrival_packet(number))
        log(f"pad {instance} -> controller {number}")

    def update(self, instance: int, state: PadState) -> None:
        number = self.slots.by_id.get(instance)
        if number is None or self.last.get(instance) == state:
            return
        self.last[instance] = state
        self.send(self.session, multi_packet(number, self.slots.mask, state))

    def removed(self, instance: int) -> None:
        number = self.slots.release(instance)
        if number is None:
            return
        self.last.pop(instance, None)
        # A packet without the pad's bit in the mask makes Wolf unplug it.
        self.send(self.session, multi_packet(number, self.slots.mask, PadState()))
        log(f"pad {instance} removed (controller {number})")


def log(msg: str) -> None:
    print(f"padbridge: {msg}", flush=True)


def wolf_sender(sock_path: str) -> Callable[[str, bytes], None]:
    def send(session: str, packet: bytes) -> None:
        try:
            wolfapi.call(sock_path, "sessions/input", {"session_id": session, "input_packet_hex": packet.hex()})
        except wolfapi.WolfError as e:
            raise BridgeError(str(e)) from e
    return send


# SDL2 through ctypes: the TV image already has libSDL2 (Moonlight uses it),
# and SDL's controller database maps each pad the way Moonlight did.
SDL_INIT_GAMECONTROLLER = 0x2000
SDL_CONTROLLERAXISMOTION, SDL_CONTROLLERBUTTONDOWN, SDL_CONTROLLERBUTTONUP = 0x650, 0x651, 0x652
SDL_CONTROLLERDEVICEADDED, SDL_CONTROLLERDEVICEREMOVED = 0x653, 0x654


def run_sdl(bridge: Bridge) -> None:
    sdl = ctypes.CDLL("libSDL2-2.0.so.0")
    sdl.SDL_GameControllerOpen.restype = ctypes.c_void_p
    sdl.SDL_GameControllerGetJoystick.restype = ctypes.c_void_p
    sdl.SDL_GameControllerGetJoystick.argtypes = [ctypes.c_void_p]
    sdl.SDL_JoystickInstanceID.argtypes = [ctypes.c_void_p]
    sdl.SDL_GameControllerGetButton.argtypes = [ctypes.c_void_p, ctypes.c_int]
    sdl.SDL_GameControllerGetButton.restype = ctypes.c_uint8
    sdl.SDL_GameControllerGetAxis.argtypes = [ctypes.c_void_p, ctypes.c_int]
    sdl.SDL_GameControllerGetAxis.restype = ctypes.c_int16
    sdl.SDL_GameControllerName.argtypes = [ctypes.c_void_p]
    sdl.SDL_GameControllerName.restype = ctypes.c_char_p
    sdl.SDL_GameControllerClose.argtypes = [ctypes.c_void_p]
    if sdl.SDL_Init(SDL_INIT_GAMECONTROLLER) != 0:
        raise BridgeError("SDL_Init failed")

    pads: dict[int, int] = {}  # instance id -> SDL_GameController*
    event = ctypes.create_string_buffer(64)  # SDL_Event is 56 bytes

    def handle() -> set[int]:
        kind, _, which = struct.unpack_from("<IIi", event.raw)
        if kind == SDL_CONTROLLERDEVICEADDED:  # which = device index
            gc = sdl.SDL_GameControllerOpen(which)
            if gc:
                inst = sdl.SDL_JoystickInstanceID(sdl.SDL_GameControllerGetJoystick(gc))
                if inst not in pads:
                    pads[inst] = gc
                    log(f"opened {sdl.SDL_GameControllerName(gc).decode(errors='replace')}")
                    bridge.added(inst)
                    return {inst}
        elif kind == SDL_CONTROLLERDEVICEREMOVED:  # which = instance id
            gc = pads.pop(which, None)
            if gc:
                bridge.removed(which)
                sdl.SDL_GameControllerClose(gc)
        elif kind in (SDL_CONTROLLERAXISMOTION, SDL_CONTROLLERBUTTONDOWN, SDL_CONTROLLERBUTTONUP):
            return {which}
        return set()

    while True:
        # Wake on the first event, take everything queued, then send one
        # packet per changed pad.
        if not sdl.SDL_WaitEventTimeout(event, 1000):
            continue
        changed = handle()
        while sdl.SDL_PollEvent(event):
            changed |= handle()
        for inst in changed:
            gc = pads.get(inst)
            if gc:
                bridge.update(inst, state_from_sdl(
                    lambda b: bool(sdl.SDL_GameControllerGetButton(gc, b)),
                    lambda a: sdl.SDL_GameControllerGetAxis(gc, a)))


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: padbridge.py <session_id>", file=sys.stderr)
        return 2
    sock = os.environ.get("WOLF_SOCKET", "/run/wolf/wolf.sock")
    try:
        run_sdl(Bridge(argv[0], wolf_sender(sock)))
    except BridgeError as e:
        log(f"stopping: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
