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
from padd import HOME_FLAG, Remote, RemoteLink, moonlight_buttons, rumble_target
from router import (A, B, BACK, DPAD_DOWN, DPAD_LEFT, DPAD_RIGHT, DPAD_UP, HOME, LEFT_BUTTON,
                    LEFT_STICK, RIGHT_BUTTON, RIGHT_STICK, START, X, Y, PadState, Router)

DEVICE = "d00000000dabc"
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
    and the device d00000000dabc, as the runner does once both screens run."""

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


# -- M6c1: a device that joined the TV (the runner's /joins) --

TV_SHELL = "couchdogs-tv-shell"
DEVICE_SHELL = f"couchdogs-{DEVICE}-shell"


def test_joined_pad_is_the_next_tv_player(rig):
    # The TV's own pad keeps player 1; the joined pad takes the lowest free one.
    rig.router.real_added(LOCAL_PAD)
    remote = Remote(rig.router)
    remote.remote_message(arrive())
    rig.router.set_joins({DEVICE: "tv"})
    remote.remote_message(state(buttons=A))

    assert rig.pad(TV_SHELL, 2).last == PadState(buttons=A)
    assert rig.pad(TV_SHELL, 2).states[0] == PadState()  # plugged at rest
    # The device's own app is let go of, not left with a held button.
    assert rig.pad(DEVICE_SHELL, 1).last == PadState()


def test_pad_arriving_after_the_join_goes_to_the_tv(rig):
    rig.router.set_joins({DEVICE: "tv"})
    remote = Remote(rig.router)
    remote.remote_message(state(buttons=B))

    assert rig.pad(TV_SHELL, 1).last == PadState(buttons=B)
    assert all(p.container == TV_SHELL for p in rig.made)


def test_leaving_the_join_puts_the_pad_back_as_moonlight_numbers_it(rig):
    rig.router.real_added(LOCAL_PAD)
    remote = Remote(rig.router)
    remote.remote_message(arrive(pad=1))
    rig.router.set_joins({DEVICE: "tv"})
    remote.remote_message({**state(buttons=A), "pad": 1})
    rig.router.set_joins({})
    remote.remote_message({**state(buttons=X), "pad": 1})

    assert rig.pad(TV_SHELL, 2).last == PadState()  # released on the TV
    assert rig.pad(DEVICE_SHELL, 2).last == PadState(buttons=X)  # pad 1 is player 2 again


def test_guide_on_a_joined_pad_goes_home_on_the_device(rig):
    remote = Remote(rig.router)
    clock = [100.0]
    rig.router.clock = lambda: clock[0]
    remote.remote_message(arrive())
    rig.router.set_joins({DEVICE: "tv"})
    remote.remote_message(state(buttons=HOME_FLAG))
    clock[0] += 0.2
    remote.remote_message(state())

    # Only that device leaves the shared screen; the TV's front is untouched.
    assert rig.home == [DEVICE]


def test_long_guide_hold_on_a_joined_pad_goes_home_on_the_device(rig):
    remote = Remote(rig.router)
    clock = [100.0]
    rig.router.clock = lambda: clock[0]
    remote.remote_message(arrive())
    rig.router.set_joins({DEVICE: "tv"})
    remote.remote_message(state(buttons=HOME_FLAG))
    clock[0] += 1.5
    rig.router.tick()

    assert rig.home == [DEVICE]


def test_joined_pad_rumble_goes_to_its_device(rig):
    rig.router.real_added(LOCAL_PAD)
    remote = Remote(rig.router)
    remote.remote_message(arrive(pad=1))
    rig.router.set_joins({DEVICE: "tv"})

    assert rig.router.owner(TV_SHELL, 2) == f"remote:{DEVICE}:1"
    assert rig.router.owner(TV_SHELL, 1) == LOCAL_PAD
    rig.router.set_joins({})
    assert rig.router.owner(TV_SHELL, 2) is None
    assert rig.router.owner(DEVICE_SHELL, 2) == f"remote:{DEVICE}:1"


def test_leave_while_joined_releases_it_on_the_tv(rig):
    remote = Remote(rig.router)
    remote.remote_message(arrive())
    rig.router.set_joins({DEVICE: "tv"})
    remote.remote_message(state(buttons=A, ls=(32767, 0)))
    remote.remote_message({"op": "leave", "device": DEVICE, "pad": 0})

    assert rig.pad(TV_SHELL, 1).last == PadState()
    assert rig.router.owner(TV_SHELL, 1) is None


def test_the_same_joins_twice_change_nothing(rig):
    remote = Remote(rig.router)
    remote.remote_message(arrive())
    rig.router.set_joins({DEVICE: "tv"})
    remote.remote_message(state(buttons=A))
    made, states = len(rig.made), list(rig.pad(TV_SHELL, 1).states)
    rig.router.set_joins({DEVICE: "tv"})

    assert len(rig.made) == made
    assert rig.pad(TV_SHELL, 1).states == states  # A still held, no release


def test_a_device_joining_another_device_plays_there(rig):
    # ADR 0025: two devices may join each other, since a device's screen only
    # ever shows its own apps (no loop). The pads move to the joined screen.
    rig.router.set_front(OTHER, OTHER_SHELL, "short")
    remote = Remote(rig.router)
    remote.remote_message(arrive())
    rig.router.set_joins({DEVICE: OTHER})
    remote.remote_message(state(buttons=A))

    assert rig.pad(OTHER_SHELL, 1).last == PadState(buttons=A)
    assert rig.pad(DEVICE_SHELL, 1).last == PadState()  # let go of at home


def test_a_device_that_joined_a_device_stops_there(rig):
    # ADR 0025: only the TV is followed one hop further. A device that joined
    # another device plays on that screen's own apps, whatever its owner is
    # watching on the TV.
    rig.router.set_front(OTHER, OTHER_SHELL, "short")
    remote = Remote(rig.router)
    remote.remote_message(arrive())
    rig.router.set_joins({OTHER: "tv", DEVICE: OTHER})
    remote.remote_message(state(buttons=A))

    assert rig.pad(OTHER_SHELL, 1).last == PadState(buttons=A)


def test_tv_physical_pad_never_moves(rig):
    rig.router.real_added(LOCAL_PAD)
    rig.router.set_joins({"tv": "tv", DEVICE: "tv"})
    rig.router.update(LOCAL_PAD, PadState(buttons=A))

    assert rig.pad(TV_SHELL, 1).last == PadState(buttons=A)


def test_rumble_target_follows_the_real_pad(rig):
    rig.router.real_added(LOCAL_PAD)
    remote = Remote(rig.router)
    remote.remote_message(arrive(pad=1))
    rig.router.set_joins({DEVICE: "tv"})

    # The TV's player 2 is the device's Moonlight pad 1: rumble goes back there.
    assert rumble_target(rig.router, TV_SHELL, 2) == ("remote", DEVICE, 1)
    assert rumble_target(rig.router, TV_SHELL, 1) == ("local", 1)
    rig.router.set_joins({})
    assert rumble_target(rig.router, DEVICE_SHELL, 2) == ("remote", DEVICE, 1)
    # Nobody plays that number any more: a device's screen still rumbles its
    # device (as before joins), the TV its local pad.
    assert rumble_target(rig.router, DEVICE_SHELL, 4) == ("remote", DEVICE, 3)
    assert rumble_target(rig.router, TV_SHELL, 2) == ("local", 2)


def test_tv_pad_back_from_sleep_gets_its_number_from_a_guest(rig):
    # The TV pad slept, a device joined and took player 1, the TV pad woke up:
    # the TV's own pad is player 1 again and the guest moves to 2.
    rig.router.real_added(LOCAL_PAD)
    rig.router.real_removed(LOCAL_PAD)
    remote = Remote(rig.router)
    remote.remote_message(arrive())
    rig.router.set_joins({DEVICE: "tv"})
    remote.remote_message(state(buttons=A))
    assert rig.router.owner(TV_SHELL, 1) == f"remote:{DEVICE}:0"

    assert rig.router.real_added(LOCAL_PAD) == 1
    assert rig.router.owner(TV_SHELL, 1) == LOCAL_PAD
    assert rig.router.owner(TV_SHELL, 2) == f"remote:{DEVICE}:0"
    # The guest's held A was let go of on player 1, not left for the TV pad.
    assert rig.pad(TV_SHELL, 1).last == PadState()
    remote.remote_message(state(buttons=B))
    assert rig.pad(TV_SHELL, 2).last == PadState(buttons=B)

    rig.router.set_joins({})
    rig.router.update(LOCAL_PAD, PadState(buttons=X))
    assert rig.router.owner(TV_SHELL, 1) == LOCAL_PAD
    assert rig.pad(TV_SHELL, 1).last == PadState(buttons=X)


# -- M6c2: the TV shows a device's screen (the runner's "tv" join entry) --

OTHER = "d00000000beef"
OTHER_SHELL = f"couchdogs-{OTHER}-shell"
VIEWER = "couchdogs-tv-watch"


def watching(rig, device=DEVICE):
    """What the runner does on a TV join: the viewer in front, then the map."""
    rig.router.set_front("tv", VIEWER, "short")
    rig.router.set_joins({"tv": device})


def test_tv_pad_plays_on_the_watched_device_after_its_own_pad(rig):
    remote = Remote(rig.router)
    remote.remote_message(arrive())
    rig.router.real_added(LOCAL_PAD)
    watching(rig)
    rig.router.update(LOCAL_PAD, PadState(buttons=A))

    # The device's own pad keeps player 1, the TV pad is its guest player 2.
    assert rig.pad(DEVICE_SHELL, 2).last == PadState(buttons=A)
    assert rig.router.owner(DEVICE_SHELL, 2) == LOCAL_PAD
    assert rig.router.owner(DEVICE_SHELL, 1) == f"remote:{DEVICE}:0"


def test_no_pad_is_plugged_into_the_viewer(rig):
    rig.router.real_added(LOCAL_PAD)
    watching(rig)
    rig.router.update(LOCAL_PAD, PadState(buttons=A))
    rig.router.set_front("tv", VIEWER, "short")  # the runner's /front every second

    assert all(p.container != VIEWER for p in rig.made)
    assert rig.pad(DEVICE_SHELL, 1).last == PadState(buttons=A)


def test_device_pad_waking_later_takes_its_number_back_from_the_tv_pad(rig):
    rig.router.real_added(LOCAL_PAD)
    watching(rig)
    rig.router.update(LOCAL_PAD, PadState(buttons=A))
    assert rig.router.owner(DEVICE_SHELL, 1) == LOCAL_PAD
    remote = Remote(rig.router)
    remote.remote_message(arrive())

    assert rig.router.owner(DEVICE_SHELL, 1) == f"remote:{DEVICE}:0"
    assert rig.router.owner(DEVICE_SHELL, 2) == LOCAL_PAD
    assert rig.pad(DEVICE_SHELL, 1).last == PadState()  # the TV pad's A let go of


def test_guide_on_a_tv_pad_while_watching_goes_home_on_the_tv(rig):
    clock = [100.0]
    rig.router.clock = lambda: clock[0]
    rig.router.real_added(LOCAL_PAD)
    watching(rig)
    rig.router.update(LOCAL_PAD, PadState(buttons=HOME))
    clock[0] += 0.2
    rig.router.update(LOCAL_PAD, PadState())

    assert rig.home == ["tv"]


def test_dropping_the_tv_entry_brings_the_tv_pad_back(rig):
    remote = Remote(rig.router)
    remote.remote_message(arrive())
    rig.router.real_added(LOCAL_PAD)
    watching(rig)
    rig.router.update(LOCAL_PAD, PadState(buttons=A))
    rig.router.set_front("tv", TV_SHELL, "short")
    rig.router.set_joins({})
    rig.router.update(LOCAL_PAD, PadState(buttons=B))

    assert rig.pad(DEVICE_SHELL, 2).last == PadState()  # released on the device
    assert rig.pad(TV_SHELL, 1).last == PadState(buttons=B)
    assert rig.router.owner(TV_SHELL, 1) == LOCAL_PAD


def test_a_device_joined_to_the_tv_plays_on_the_watched_device(rig):
    # OTHER joined the TV, the TV shows DEVICE: OTHER's pad goes to DEVICE's
    # front, one level only.
    rig.router.set_front(OTHER, OTHER_SHELL, "short")
    remote = Remote(rig.router)
    remote.remote_message(arrive())
    remote.remote_message(arrive(device=OTHER))
    rig.router.set_front("tv", VIEWER, "short")
    rig.router.set_joins({"tv": DEVICE, OTHER: "tv"})
    remote.remote_message({**state(buttons=X), "device": OTHER})

    assert rig.pad(DEVICE_SHELL, 2).last == PadState(buttons=X)
    assert rig.router.owner(DEVICE_SHELL, 2) == f"remote:{OTHER}:0"
    assert all(p.container != VIEWER for p in rig.made)


@pytest.mark.parametrize("joins", [
    {"tv": "dabc"},              # not a device id
    {"tv": "tv"},
    {"tv": "../x"},
    {"dabc": "tv"},
    {DEVICE: "dabc"},           # not a device id
    {"dabc": OTHER},             # not a device id either
])
def test_odd_join_maps_are_ignored(rig, joins):
    rig.router.real_added(LOCAL_PAD)
    remote = Remote(rig.router)
    remote.remote_message(arrive())
    rig.router.set_joins(joins)
    rig.router.update(LOCAL_PAD, PadState(buttons=A))
    remote.remote_message(state(buttons=B))

    assert rig.pad(TV_SHELL, 1).last == PadState(buttons=A)
    assert rig.pad(DEVICE_SHELL, 1).last == PadState(buttons=B)


def test_a_cycle_in_the_map_keeps_both_home(rig):
    # The runner refuses cycles; a map that has one anyway changes nothing.
    rig.router.real_added(LOCAL_PAD)
    remote = Remote(rig.router)
    remote.remote_message(arrive())
    rig.router.set_joins({"tv": DEVICE, DEVICE: "tv"})
    rig.router.update(LOCAL_PAD, PadState(buttons=A))
    remote.remote_message(state(buttons=B))

    assert rig.pad(TV_SHELL, 1).last == PadState(buttons=A)
    assert rig.pad(DEVICE_SHELL, 1).last == PadState(buttons=B)


SECOND_PAD = "/dev/input/event21"


def test_a_tv_pad_that_connects_while_watching_gets_its_own_number_back_home(rig):
    # Final review I1: the first TV pad plays on the device, so a free-number
    # count of the TV's screen alone gave the second one player 1 too.
    rig.router.real_added(LOCAL_PAD)
    watching(rig)
    assert rig.router.real_added(SECOND_PAD) == 2
    rig.router.set_front("tv", TV_SHELL, "short")
    rig.router.set_joins({})

    assert rig.router.owner(TV_SHELL, 1) == LOCAL_PAD
    assert rig.router.owner(TV_SHELL, 2) == SECOND_PAD


def test_a_tv_pad_coming_home_moves_a_guest_off_its_number(rig):
    # Final review I1: OTHER joined the TV before the TV pad woke up, the TV
    # shows DEVICE; on Home OTHER's pad must not keep the TV pad's player 1.
    rig.router.set_front(OTHER, OTHER_SHELL, "short")
    remote = Remote(rig.router)
    remote.remote_message(arrive(device=OTHER))
    rig.router.real_added(LOCAL_PAD)
    rig.router.set_front("tv", VIEWER, "short")
    rig.router.set_joins({"tv": DEVICE, OTHER: "tv"})
    rig.router.set_front("tv", TV_SHELL, "short")
    rig.router.set_joins({OTHER: "tv"})

    assert rig.router.owner(TV_SHELL, 1) == LOCAL_PAD
    assert rig.router.owner(TV_SHELL, 2) == f"remote:{OTHER}:0"


# -- a hold's progress (ADR 0033) -------------------------------------------

def test_a_hold_notice_goes_to_the_screen_s_overlay_or_the_device_s_stream():
    from padd import Notices
    posts = []
    sent = []

    class Link:
        def send(self, message):
            sent.append(message)
            return True

    notices = Notices("http://runner:8980", post=lambda url, body: posts.append((url, body)) or True)
    notices.link = Link()

    # On its own screen: the screen's overlay, through the runner (the TV's bare
    # route, a device's own path).
    notices._send("tv", "Home", True)
    notices._send("d0123456789ab", "Home", True)
    notices._send("tv", "Home", False)
    assert posts == [
        ("http://runner:8980/notify", {"op": "progress", "label": "Home", "seconds": 1.0}),
        ("http://runner:8980/screens/d0123456789ab/notify",
         {"op": "progress", "label": "Home", "seconds": 1.0}),
        ("http://runner:8980/notify", {"op": "cancel"}),
    ]
    assert sent == []

    # Joined to another screen: the person sees that screen, so its stream draws
    # the pill, from one start and one cancel.
    notices._send("d0123456789ab", "Leave", True)
    notices._send("d0123456789ab", "Leave", False)
    assert sent == [{"op": "hold", "device": "d0123456789ab", "down": True, "seconds": 1.0},
                    {"op": "hold", "device": "d0123456789ab", "down": False, "seconds": 1.0}]
    assert len(posts) == 3


def test_a_notice_never_waits_for_a_slow_runner():
    from padd import Notices
    posts = []

    def post(url, body):
        posts.append(url)
        return False  # the runner is down

    notices = Notices("http://runner:8980", post=post)
    notices.hold(1, "tv", "Home", True)
    deadline = time.monotonic() + 2
    while not posts and time.monotonic() < deadline:
        time.sleep(0.01)
    assert posts == ["http://runner:8980/notify"]


def test_a_keyboard_escape_hold_arrives_as_a_hold_without_a_pad(rig):
    # A laptop has no pad at all, so the server's lone-Escape hold names only the
    # device (control.cpp), and the router runs the pill and the Home a lone Back
    # on that device's pad gets. A malformed one is dropped and logged once.
    remote = Remote(rig.router)
    holds = []
    rig.router.on_hold = lambda player, screen, label, down: holds.append((player, screen, label, down))
    # An app in front: at its own home a device shows no pill (Home changes nothing).
    rig.router.set_front(DEVICE, "couchdogs-app-es-de", "short")

    remote.remote_message({"op": "hold_start", "device": DEVICE})
    remote.remote_message({"op": "hold_home", "device": DEVICE})
    assert holds == [(None, DEVICE, "Home", True), (None, DEVICE, "Home", False)]
    assert rig.home == [DEVICE]

    remote.remote_message({"op": "hold_start", "device": ""})
    remote.remote_message({"op": "hold_start", "device": "d:x"})
    remote.remote_message({"op": "hold_start"})
    assert len(remote._logged) == 1
    assert rig.home == [DEVICE]


def test_a_remote_battery_is_kept_per_pad_until_it_leaves(rig):
    remote = Remote(rig.router)
    remote.remote_message(arrive())
    key = f"remote:{DEVICE}:0"
    assert remote.battery(key) == (None, False)
    remote.remote_message({"op": "battery", "device": DEVICE, "pad": 0, "percent": 55,
                           "charging": True})
    assert remote.battery(key) == (55, True)
    remote.remote_message({"op": "battery", "device": DEVICE, "pad": 0, "percent": None,
                           "charging": False})
    assert remote.battery(key) == (None, False)
    remote.remote_message({"op": "battery", "device": DEVICE, "pad": 0, "percent": 900,
                           "charging": "yes"})
    assert remote.battery(key) == (100, False)  # clamped, only true is charging
    remote.remote_message({"op": "leave", "device": DEVICE, "pad": 0})
    assert remote.battery(key) == (None, False)
    assert key not in remote._battery
