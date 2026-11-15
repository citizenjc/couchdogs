"""Remote Moonlight pads (M6a Task 9): the server's control channel forwards a
device's pads to padd as arrive/state/leave datagrams, padd routes them to that
device's screen only, and rumble travels back to the server.

The wire format and the flags are the brief's: Moonlight's CONTROLLER_BTN bits
(moonlight/control.hpp:177 at Wolf's dfbcda0), which are inputtino's own button
bits for everything a pad has, Guide included.
"""
import json
import socket
import time

import pytest
from padd import HOME_FLAG, Remote, RemoteLink, moonlight_buttons
from router import (A, B, BACK, DPAD_DOWN, DPAD_LEFT, DPAD_RIGHT, DPAD_UP, HOME, LEFT_BUTTON,
                    LEFT_STICK, RIGHT_BUTTON, RIGHT_STICK, START, X, Y, PadState, Router)

DEVICE = "dabc"
LOCAL_PAD = "/dev/input/event20"


class FakePad:
    def __init__(self, container, player):
        self.container = container
        self.player = player
        self.states = []
        self.closed = False

    def set(self, state):
        self.states.append(state)

    def nodes(self):
        return [f"/dev/input/fake-{self.container}-{self.player}"]

    def close(self):
        self.closed = True

    @property
    def last(self):
        return self.states[-1]


class Rig:
    """A router with its plugs run inline and both screens' fronts named: the TV
    and the device dabc, as the runner does once both screens run."""

    def __init__(self):
        self.made = []
        self.injected = []
        self.removed = []
        self.home = []
        self.errors = []
        self.router = Router(self.make_pad, self.inject, self.remove, self.home.append,
                             spawn=lambda job: job(), on_error=self.errors.append)
        self.router.set_front("tv", "couchdogs-tv-shell", "short")
        self.router.set_front(DEVICE, f"couchdogs-{DEVICE}-shell", "short")

    def make_pad(self, container, player):
        pad = FakePad(container, player)
        self.made.append(pad)
        return pad

    def inject(self, container, pad):
        self.injected.append((container, pad))

    def remove(self, container, pad):
        self.removed.append((container, pad))

    def pad(self, container, player=1):
        found = [p for p in self.made if p.container == container and p.player == player]
        assert len(found) == 1, found
        return found[0]


@pytest.fixture
def rig():
    return Rig()


def state(buttons=0, lt=0, rt=0, ls=(0, 0), rs=(0, 0)):
    return {"op": "state", "device": DEVICE, "pad": 0, "buttons": buttons,
            "lt": lt, "rt": rt, "lx": ls[0], "ly": ls[1], "rx": rs[0], "ry": rs[1]}


def arrive(pad=0, device=DEVICE):
    return {"op": "arrive", "device": device, "pad": pad}


def test_remote_pad_goes_to_its_screen(rig):
    remote = Remote(rig.router)
    remote.remote_message(arrive())
    remote.remote_message(state(buttons=A, lt=7, rt=9, ls=(100, -200)))

    screen = rig.pad(f"couchdogs-{DEVICE}-shell", 1)
    assert screen.states == [PadState(), PadState(buttons=A, lt=7, rt=9, ls=(100, -200))]
    # Nothing of it went to the TV: the local screen keeps only its own pads.
    assert [p.container for p in rig.made] == [f"couchdogs-{DEVICE}-shell"]


def test_remote_state_without_arrival_adds_the_pad(rig):
    # Older Moonlight clients send no CONTROLLER_ARRIVAL.
    remote = Remote(rig.router)
    remote.remote_message(state(buttons=B))

    assert rig.pad(f"couchdogs-{DEVICE}-shell", 1).last == PadState(buttons=B)


def test_remote_guide_goes_home_on_its_screen(rig):
    remote = Remote(rig.router)
    clock = [100.0]
    rig.router.clock = lambda: clock[0]
    remote.remote_message(arrive())
    remote.remote_message(state(buttons=HOME_FLAG))
    clock[0] += 0.2
    remote.remote_message(state())

    assert rig.home == [DEVICE]
    assert all(not s.buttons & HOME for s in rig.pad(f"couchdogs-{DEVICE}-shell").states)


def test_remote_leave_releases(rig):
    # Review focus 5: a device that leaves mid-press must not leave a button held
    # in the app nobody is looking at.
    remote = Remote(rig.router)
    remote.remote_message(arrive())
    remote.remote_message(state(buttons=A, ls=(32767, 0)))
    remote.remote_message({"op": "leave", "device": DEVICE, "pad": 0})

    assert rig.pad(f"couchdogs-{DEVICE}-shell").last == PadState()
    # A leave for a pad padd never saw is a no-op, not an error.
    remote.remote_message({"op": "leave", "device": DEVICE, "pad": 3})
    assert remote._logged == set()


def test_remote_pads_are_numbered_by_moonlight(rig):
    # Pad index N is Moonlight's controller number, so two pads never share a
    # virtual pad, and player 3 is pad 2.
    remote = Remote(rig.router)
    remote.remote_message(arrive(pad=0))
    remote.remote_message(arrive(pad=2))
    remote.remote_message({**state(buttons=A), "pad": 2})

    assert rig.pad(f"couchdogs-{DEVICE}-shell", 1).last == PadState()
    assert rig.pad(f"couchdogs-{DEVICE}-shell", 3).last == PadState(buttons=A)


def test_moonlight_buttons_map():
    expected = {
        0x0001: DPAD_UP, 0x0002: DPAD_DOWN, 0x0004: DPAD_LEFT, 0x0008: DPAD_RIGHT,
        0x0010: START, 0x0020: BACK, 0x0040: LEFT_STICK, 0x0080: RIGHT_STICK,
        0x0100: LEFT_BUTTON, 0x0200: RIGHT_BUTTON, 0x0400: HOME,
        0x1000: A, 0x2000: B, 0x4000: X, 0x8000: Y,
    }
    for flag, bit in expected.items():
        assert list(moonlight_buttons(flag).values()) == [bit], hex(flag)
    assert HOME_FLAG == HOME  # Moonlight's SPECIAL_FLAG is inputtino's HOME
    assert moonlight_buttons(0) == {}
    assert moonlight_buttons(0x1000 | 0x0400) == {"A": A, "GUIDE": HOME}
    # The flags a pad-only console has no button for are dropped, not passed on:
    # inputtino's CONTROLLER_BTN has no paddle, touchpad or misc bit.
    assert moonlight_buttons(0x010000 | 0x100000 | 0x200000) == {}
    # buttonFlags2 carries the same 32-bit flags in its high half.
    assert moonlight_buttons((0x0001 << 16) | 0x1000) == {"A": A}


def wait_for(predicate, timeout=2.0):
    """Waits until `predicate()` is true: the link's reader runs on its own
    thread, so a case cannot assume the datagram it sent was already handled."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_rumble_goes_back_to_server(rig, tmp_path):
    server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    server.bind(str(tmp_path / "server.sock"))
    server.settimeout(2.0)
    link = RemoteLink(rig.router, directory=str(tmp_path))
    try:
        link.start()
        client = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        client.sendto(json.dumps(state(buttons=A)).encode(), str(tmp_path / "remote.sock"))
        assert wait_for(lambda: bool(rig.made))
        assert rig.pad(f"couchdogs-{DEVICE}-shell").last == PadState(buttons=A)

        # The pad the state made rumbles: padd forwards it to the server, which
        # sends it back to the device's Moonlight client.
        link.remote.rumble(DEVICE, 0, 0x1234, 0xFFFF)
        got = json.loads(server.recv(4096))
        assert got == {"op": "rumble", "device": DEVICE, "pad": 0, "low": 0x1234, "high": 0xFFFF}
    finally:
        link.close()
        server.close()


def test_tv_pads_unchanged(rig):
    # A physical pad belongs to the TV whatever else is in front: set_front for a
    # device's screen must not move it (the router's own tests cover the rest).
    rig.router.real_added(LOCAL_PAD)
    rig.router.update(LOCAL_PAD, PadState(buttons=A))

    assert rig.pad("couchdogs-tv-shell").last == PadState(buttons=A)
    assert [p.container for p in rig.made] == ["couchdogs-tv-shell"]
