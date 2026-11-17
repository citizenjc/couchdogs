"""stack/images/screen/input.py: couchdogs-input's datagrams, keys and touch.

There is no X server and no GTK here: the backend is a fake keyboard that records
what would be injected, and the cursor is a recorder. GTK is imported only inside
run_gtk, which these tests do not call."""
import json
import socket
import stat
import sys

import pytest

from conftest import STACK

# No __pycache__ in images/: test_images reads every file there as text.
sys.dont_write_bytecode = True
sys.path.insert(0, str(STACK / "images/screen"))
import input as screen_input  # noqa: E402

# The keysyms a real X keyboard has for the names below (X11/keysymdef.h).
NAMED_KEYSYMS = {
    "Return": 0xFF0D, "Escape": 0xFF1B, "BackSpace": 0xFF08, "Tab": 0xFF09,
    "space": 0x0020, "Left": 0xFF51, "Up": 0xFF52, "Right": 0xFF53, "Down": 0xFF54,
    "Shift_L": 0xFFE1, "Control_L": 0xFFE3, "Alt_L": 0xFFE9,
}

class FakeX:
    """The X backend's methods, recording calls instead of injecting them.

    The keymap is a real one's shape: keycode -> keysyms level by level, so shift
    levels can be tested. Only the keys added below exist, which is what the
    spare-keycode path needs."""

    def __init__(self, width=1280, height=720):
        self.width = width
        self.height = height
        self.calls = []
        self.keymap = {}  # keycode -> keysyms per level
        self.codes = {}  # keysym -> keycode
        self.spare = 200
        for code, levels in ((38, (0x61, 0x41)), (56, (0x62, 0x42)), (36, (0xFF0D,)),
                             (50, (0xFFE1,)), (10, (0x31, 0x21))):
            self.keymap[code] = levels
            for keysym in levels:
                self.codes[keysym] = code

    def screen_size(self):
        return (self.width, self.height)

    def move_abs(self, x, y):
        self.calls.append(("move_abs", x, y))

    def move_rel(self, dx, dy):
        self.calls.append(("move_rel", dx, dy))

    def button(self, xbutton, down):
        self.calls.append(("button", xbutton, down))

    def key(self, keycode, down):
        self.calls.append(("key", keycode, down))

    def keysym(self, name):
        if len(name) == 1:
            return ord(name)
        return NAMED_KEYSYMS.get(name, 0x1000 + len(self.codes))

    def keycode_for(self, keysym):
        return self.codes.get(keysym, 0)

    def levels(self, keycode):
        return self.keymap.get(keycode, ())

    def spare_keycode(self):
        return self.spare

    def remap(self, keycode, keysyms):
        self.calls.append(("remap", keycode, tuple(keysyms)))
        if keysyms and keysyms[0]:
            self.keymap[keycode] = tuple(keysyms)
        else:
            self.keymap.pop(keycode, None)

class FakeCursor:
    def __init__(self):
        self.calls = []

    def show(self, x, y):
        self.calls.append(("show", x, y))

    def hide(self):
        self.calls.append(("hide",))

@pytest.fixture
def x():
    return FakeX()

@pytest.fixture
def cursor():
    return FakeCursor()

@pytest.fixture
def inp(x, cursor):
    return screen_input.Input(x, cursor)

@pytest.fixture
def logged(monkeypatch):
    lines = []
    monkeypatch.setattr(screen_input, "log", lines.append)
    return lines

def feed(inp, **op):
    return inp.feed(op)

# --- datagrams --------------------------------------------------------------

def test_a_datagram_that_is_not_json_or_unknown_is_dropped_once(inp, logged):
    daemon = screen_input.Daemon(inp)
    for payload in (b"not json", b"not json", b"[1,2,3]", b'{"op":"nope"}', b'{"op":7}',
                    b'{"no":"op"}'):
        assert daemon.handle(payload) is False
    assert inp.backend.calls == []
    # One line per kind, and the payload itself is never in it.
    assert logged == ["ignoring a datagram that is not JSON",
                      "ignoring a datagram that is not a JSON object",
                      "ignoring an unknown op"]

def test_bytes_that_are_not_utf8_are_dropped(inp, logged):
    daemon = screen_input.Daemon(inp)
    assert daemon.handle(b'\xff\xfe{"op":"release"}') is False
    assert logged == ["ignoring a datagram that is not UTF-8"]

def test_abs_places_the_pointer_at_a_fraction_of_the_screen(inp, x):
    feed(inp, op="abs", x=0.5, y=0.25)
    feed(inp, op="abs", x=2, y=-1)
    feed(inp, op="abs", x="half", y=0.5)
    assert x.calls == [("move_abs", 640, 180), ("move_abs", 1279, 0)]

def test_rel_moves_the_pointer_and_shows_the_cursor(inp, x, cursor):
    feed(inp, op="rel", dx=10, dy=-5)
    assert x.calls == [("move_rel", 10, -5)]
    assert cursor.calls == [("show", 650, 355)]
    # An absolute jump (a tap) leaves the arrow at the wrong place: hide it.
    feed(inp, op="abs", x=0.1, y=0.1)
    assert cursor.calls[-1] == ("hide",)

def test_rel_without_numbers_is_ignored(inp, x):
    feed(inp, op="rel", dx=1.5, dy=2)
    feed(inp, op="rel", dx=True, dy=2)
    feed(inp, op="rel", dy=2)
    assert x.calls == []

def test_buttons_map_moonlight_numbers_to_x(inp, x):
    for button in (1, 2, 3, 4, 5):
        feed(inp, op="button", button=button, down=True)
    for button in (1, 2, 3, 4, 5):
        feed(inp, op="button", button=button, down=False)
    assert [call[1] for call in x.calls] == [1, 2, 3, 8, 9, 1, 2, 3, 8, 9]
    assert [call[2] for call in x.calls] == [True] * 5 + [False] * 5

def test_a_button_is_not_released_twice_and_bad_ones_are_ignored(inp, x):
    feed(inp, op="button", button=1, down=False)  # never went down
    feed(inp, op="button", button=6, down=True)
    feed(inp, op="button", button=1, down="yes")
    assert x.calls == []
    feed(inp, op="button", button=1, down=True)
    feed(inp, op="button", button=1, down=False)
    feed(inp, op="button", button=1, down=False)
    assert x.calls == [("button", 1, True), ("button", 1, False)]

def test_scroll_accumulates_to_whole_notches(inp, x):
    feed(inp, op="scroll", dy=100)
    assert x.calls == []
    feed(inp, op="scroll", dy=20)  # 120: one notch up is button 4
    assert x.calls == [("button", 4, True), ("button", 4, False)]
    x.calls.clear()
    feed(inp, op="scroll", dy=-260)  # two notches down, 20 left over
    assert x.calls == [("button", 5, True), ("button", 5, False)] * 2
    x.calls.clear()
    feed(inp, op="scroll", dy=-100)  # the remainder plus this is one notch
    assert x.calls == [("button", 5, True), ("button", 5, False)]

def test_hscroll_is_its_own_accumulator(inp, x):
    feed(inp, op="hscroll", dx=120)
    feed(inp, op="hscroll", dx=-120)
    assert x.calls == [("button", 7, True), ("button", 7, False),
                       ("button", 6, True), ("button", 6, False)]

def test_keys_are_typed_by_keycode_and_held(inp, x):
    feed(inp, op="key", vk=0x41, down=True)
    feed(inp, op="key", vk=0x41, down=False)
    feed(inp, op="key", vk=0x41, down=False)  # not held any more
    assert x.calls == [("key", 38, True), ("key", 38, False)]

def test_a_virtual_key_the_keymap_does_not_have_is_ignored(inp, x):
    feed(inp, op="key", vk=0x5A, down=True)  # "z": not on this fake keyboard
    feed(inp, op="key", vk=0x10000, down=True)
    feed(inp, op="key", vk=0x41, down=1)
    assert x.calls == []

def test_enter_and_arrows_have_keycodes(inp, x):
    feed(inp, op="key", vk=0x0D, down=True)
    assert x.calls == [("key", 36, True)]

def test_text_types_each_character(inp, x):
    feed(inp, op="text", text="ab")
    assert x.calls == [("key", 38, True), ("key", 38, False),
                       ("key", 56, True), ("key", 56, False)]

def test_text_holds_shift_for_a_shifted_level(inp, x):
    feed(inp, op="text", text="A")
    # "A" is the second level of the "a" key: shift down, key, shift up.
    assert x.calls == [("key", 50, True), ("key", 38, True), ("key", 38, False),
                       ("key", 50, False)]

def test_text_remaps_a_spare_keycode_for_a_character_the_keyboard_lacks(inp, x):
    feed(inp, op="text", text="\u20ac")  # the euro sign: no key on this keyboard
    keysym = 0x01000000 + 0x20AC  # X's Unicode keysym range
    assert x.calls == [("remap", 200, (keysym,)), ("key", 200, True),
                       ("key", 200, False), ("remap", 200, (0,))]

def test_text_is_capped_at_one_moonlight_packet(inp, x):
    feed(inp, op="text", text="a" * 40)
    assert len(x.calls) == 2 * screen_input.MAX_TEXT

def test_text_that_is_not_a_string_is_ignored(inp, x):
    feed(inp, op="text", text=7)
    assert x.calls == []

# --- touch ------------------------------------------------------------------

def test_a_tap_is_one_click_at_the_landing_point(inp, x):
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    assert x.calls == [("move_abs", 640, 360)]  # placed, not pressed
    feed(inp, op="touch", id=1, event="move", x=0.505, y=0.5)  # a shaky thumb
    assert x.calls == [("move_abs", 640, 360)]
    feed(inp, op="touch", id=1, event="up", x=0.505, y=0.5)
    assert x.calls == [("move_abs", 640, 360), ("move_abs", 640, 360),
                       ("button", 1, True), ("button", 1, False)]

def test_a_finger_that_moves_drags(inp, x):
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    x.calls.clear()
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.6)  # 72 px: past the slop
    assert x.calls == [("move_abs", 640, 360), ("button", 1, True), ("move_abs", 640, 432)]
    x.calls.clear()
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.7)
    assert x.calls == [("move_abs", 640, 504)]  # follows, still held
    x.calls.clear()
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.7)
    assert x.calls == [("button", 1, False)]  # a drag releases, it does not click

def test_two_fingers_scroll_and_never_click(inp, x):
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    feed(inp, op="touch", id=2, event="down", x=0.6, y=0.5)
    x.calls.clear()
    # Both fingers up by 5% of the height: one notch, fingers up scroll down.
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.45)
    feed(inp, op="touch", id=2, event="move", x=0.6, y=0.45)
    assert x.calls == [("button", 5, True), ("button", 5, False)]
    x.calls.clear()
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.45)
    feed(inp, op="touch", id=2, event="up", x=0.6, y=0.45)
    assert x.calls == []  # no click ever

def test_a_second_finger_lets_go_of_a_drag_first(inp, x):
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.6)
    x.calls.clear()
    feed(inp, op="touch", id=2, event="down", x=0.7, y=0.5)
    assert x.calls == [("button", 1, False)]
    x.calls.clear()
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.6)
    feed(inp, op="touch", id=2, event="up", x=0.7, y=0.5)
    assert x.calls == []

def test_cancel_releases_without_a_click(inp, x):
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    feed(inp, op="touch", id=1, event="cancel", x=0.5, y=0.5)
    assert x.calls == [("move_abs", 640, 360)]  # a tap that was cancelled
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.5)
    assert x.calls == [("move_abs", 640, 360)]
    # A drag that is cancelled lets go of the button and clicks nothing.
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.6)
    x.calls.clear()
    feed(inp, op="touch", id=1, event="cancel", x=0.5, y=0.6)
    assert x.calls == [("button", 1, False)]

def test_a_touch_for_a_finger_that_is_not_down_is_ignored(inp, x):
    feed(inp, op="touch", id=3, event="move", x=0.5, y=0.5)
    feed(inp, op="touch", id=3, event="up", x=0.5, y=0.5)
    assert x.calls == []

def test_scrolling_continues_when_a_finger_leaves(inp, x):
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    feed(inp, op="touch", id=2, event="down", x=0.6, y=0.5)
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.4)
    x.calls.clear()
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.4)
    feed(inp, op="touch", id=2, event="move", x=0.6, y=0.4)  # 72 px: two notches
    assert x.calls == [("button", 5, True), ("button", 5, False)] * 2

# --- letting go -------------------------------------------------------------

def test_release_lets_go_of_every_held_button_and_key(inp, x):
    feed(inp, op="button", button=1, down=True)
    feed(inp, op="key", vk=0x41, down=True)
    feed(inp, op="key", vk=0x0D, down=True)
    x.calls.clear()
    feed(inp, op="release")
    assert ("button", 1, False) in x.calls
    assert ("key", 38, False) in x.calls and ("key", 36, False) in x.calls
    # And nothing is held any more, so a key up now is not sent.
    x.calls.clear()
    feed(inp, op="key", vk=0x41, down=False)
    feed(inp, op="button", button=1, down=False)
    assert x.calls == []

def test_release_ends_a_touch_gesture(inp, x):
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.6)
    x.calls.clear()
    feed(inp, op="release")
    assert x.calls == [("button", 1, False)]
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.6)
    assert x.calls == [("button", 1, False)]

# --- the socket -------------------------------------------------------------

def test_the_socket_lives_in_the_screens_run_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert screen_input.socket_path() == tmp_path / "input.sock"
    # docker exec does not see the entrypoint's export; the screen's run
    # directory is the fallback (the volume the server also mounts).
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert screen_input.socket_path().as_posix() == "/run/couchdogs/input.sock"

def test_bind_replaces_a_stale_file_and_opens_the_socket(tmp_path):
    # A socket file from a dead daemon would make bind fail for ever.
    path = tmp_path / "input.sock"
    path.write_text("stale")
    sock = screen_input.bind(path)
    try:
        assert stat.S_IMODE(path.stat().st_mode) == 0o777  # the server is uid 1000
        sender = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            sender.sendto(b'{"op":"abs","x":0.5,"y":0.5}', str(path))
            daemon = screen_input.Daemon(screen_input.Input(FakeX()))
            daemon.handle(sock.recv(screen_input.MAX_DATAGRAM))
            assert daemon.input.backend.calls == [("move_abs", 640, 360)]
        finally:
            sender.close()
    finally:
        sock.close()

def test_a_datagram_over_4k_is_not_a_datagram(tmp_path):
    assert screen_input.MAX_DATAGRAM == 4096
    path = tmp_path / "input.sock"
    sock = screen_input.bind(path)
    try:
        sender = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            sender.sendto(b"x" * 8192, str(path))
            text = sock.recv(screen_input.MAX_DATAGRAM)
        finally:
            sender.close()
        assert len(text) == screen_input.MAX_DATAGRAM
        daemon = screen_input.Daemon(screen_input.Input(FakeX()))
        assert daemon.handle(text) is False  # truncated: not JSON any more
    finally:
        sock.close()

def test_nothing_logs_a_key_or_a_coordinate(inp, logged):
    daemon = screen_input.Daemon(inp)
    for op in ({"op": "key", "vk": 0x41, "down": True},
               {"op": "text", "text": "secret"},
               {"op": "abs", "x": 0.25, "y": 0.75},
               {"op": "nonsense"}):
        daemon.handle(json.dumps(op).encode())
    assert logged == ["ignoring an unknown op"]
    assert "secret" not in "".join(logged)

def test_main_reports_a_display_it_cannot_use(tmp_path, monkeypatch, logged):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))

    def no_display():
        raise RuntimeError("cannot open the X display")

    monkeypatch.setattr(screen_input, "XTestBackend", no_display)
    assert screen_input.main() == 1
    assert logged == ["cannot use the X display: cannot open the X display"]
