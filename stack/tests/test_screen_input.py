"""stack/images/screen/input.py: couchdogs-input's datagrams, keys and touch.

There is no X server and no GTK here: the backend is a fake keyboard that records
what would be injected."""
import json
import math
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
    "Shift_L": 0xFFE1, "Shift_R": 0xFFE2, "Control_L": 0xFFE3, "Alt_L": 0xFFE9,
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
        # The same calls with the fake clock's time, for the spare path's timing.
        self.timeline = []
        self.clock = None
        # Free keycodes, highest first: the spare path picks from them, so they
        # must stay free unless something maps them.
        self.spares = list(range(200, 185, -1))
        for code, levels in ((38, (0x61, 0x41)), (56, (0x62, 0x42)), (36, (0xFF0D,)),
                             (50, (0xFFE1,)), (62, (0xFFE2,)), (10, (0x31, 0x21))):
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
        self.timeline.append(("key", keycode, self._now()))

    def keysym(self, name):
        if len(name) == 1:
            return ord(name)
        return NAMED_KEYSYMS.get(name, 0x1000 + len(self.codes))

    def keycode_for(self, keysym):
        return self.codes.get(keysym, 0)

    def levels(self, keycode):
        return self.keymap.get(keycode, ())

    def spare_keycodes(self, count):
        return [code for code in self.spares if not self.keymap.get(code)][:count]

    def remap(self, keycode, keysyms):
        self.calls.append(("remap", keycode, tuple(keysyms)))
        self.timeline.append(("remap", keycode, self._now()))
        if keysyms and keysyms[0]:
            self.keymap[keycode] = tuple(keysyms)
        else:
            self.keymap.pop(keycode, None)

    def _now(self):
        return self.clock.now if self.clock is not None else 0.0

class FakeClock:
    """Time the spare keycode's holds and waits can be spent in without sleeping."""

    def __init__(self):
        self.now = 0.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def make(x, **kwargs):
    """An Input on `x`, with the dead keys it maps at start left out of the
    calls, so a test sees only what its own datagrams do."""
    inp = screen_input.Input(x, **kwargs)
    x.calls.clear()
    x.timeline.clear()
    return inp


@pytest.fixture
def x():
    return FakeX()

@pytest.fixture
def clock():
    return FakeClock()

@pytest.fixture
def inp(x):
    return make(x)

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

def test_rel_moves_the_pointer(inp, x):
    feed(inp, op="rel", dx=10, dy=-5)
    assert x.calls == [("move_rel", 10, -5)]
    # Gamescope draws the pointer itself; the daemon only tracks where it is.
    assert inp.pointer == (650, 355)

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

def test_text_remaps_a_spare_keycode_for_a_character_the_keyboard_lacks(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="text", text="\u20ac")  # the euro sign: no key on this keyboard
    keysym = 0x01000000 + 0x20AC  # X's Unicode keysym range
    # The mapping stays: clients fetch the keymap asynchronously, so reverting in
    # the same burst as the press lost the character (the review's I2).
    assert x.calls == [("remap", 200, (keysym,)), ("key", 200, True),
                       ("key", 200, False)]


def test_a_spare_keycode_goes_back_after_two_seconds_without_text(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="text", text="\u20ac")
    x.calls.clear()
    # Another op a second later: still inside the hold, so nothing is reverted.
    clock.now = 1.0
    feed(inp, op="abs", x=0.5, y=0.5)
    assert ("remap", 200, (0,)) not in x.calls
    # And the next op after two seconds reverts it, before doing its own work.
    clock.now = 2.5
    x.calls.clear()
    feed(inp, op="key", vk=0x41, down=True)
    assert x.calls == [("remap", 200, (0,)), ("key", 38, True)]


def test_the_worker_tick_reverts_it_with_no_op_at_all(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="text", text="\u20ac")
    x.calls.clear()
    clock.now = 3.0
    inp.tick()
    assert x.calls == [("remap", 200, (0,))]
    # Twice is harmless: nothing is mapped any more.
    x.calls.clear()
    inp.tick()
    assert x.calls == []


def test_the_spare_keycodes_rotate(x, clock):
    inp = make(x, clock=clock, sleep=clock.sleep)
    euro = 0x01000000 + 0x20AC
    feed(inp, op="text", text="\u20ac\u00df")
    # Two different characters take two keycodes, so the first one's mapping is
    # not pulled out from under a client that has not fetched it yet.
    assert [call for call in x.calls if call[0] == "remap"] == [("remap", 200, (euro,)),
                                                               ("remap", 199, (0xDF,))]
    # Neither of those slots had been pressed before, so no wait was needed.
    assert clock.slept == []


def test_a_slot_already_holding_the_character_is_reused(x, clock):
    inp = make(x, clock=clock, sleep=clock.sleep)
    euro = 0x01000000 + 0x20AC
    feed(inp, op="text", text="\u20ac\u00df\u20ac")
    # The third character is the first one again, so slot 200 is used as it is:
    # two mappings, not three, and no wait on its own keysym.
    assert [call for call in x.calls if call[0] == "remap"] == [("remap", 200, (euro,)),
                                                               ("remap", 199, (0xDF,))]
    assert clock.slept == []


def test_a_burst_of_spare_characters_never_reuses_a_slot_too_soon(x, clock):
    # Nine characters the keyboard has no keycode for in one text op (a paste, or
    # an IME commit): the pool is eight, so one slot comes round again. Its last
    # press must be old enough for the clients to have fetched its keysym before it
    # is rewritten, or the earlier character resolves as the later one (I-B).
    x.clock = clock
    inp = make(x, clock=clock, sleep=clock.sleep)
    chars = "\u20ac\u00df\u00f8\u00e6\u0142\u00f0\u00fe\u0153\u00bf"
    assert len(set(chars)) == 9
    feed(inp, op="text", text=chars)

    pressed_at = {}
    for kind, keycode, at in x.timeline:
        if kind == "remap":
            if keycode in pressed_at:
                assert at - pressed_at[keycode] >= screen_input.SPARE_REMAP_HOLD_S
        else:
            pressed_at[keycode] = at
    # Every character was mapped before its press (the draw held the keysym the
    # remap just put there), and no keysym went to two slots.
    mapped = {}
    presses = []
    for call in x.calls:
        if call[0] == "remap":
            mapped[call[1]] = call[2][0]
        elif call[0] == "key" and call[2]:
            presses.append(mapped.get(call[1]))
    assert presses == [screen_input.keysym_for(char) for char in chars]
    assert len([call for call in x.calls if call[0] == "remap"]) == 9
    assert len({call[1] for call in x.calls if call[0] == "remap"}) == 8
    # Only the ninth character had to wait for a slot.
    assert clock.slept == [screen_input.SPARE_REMAP_HOLD_S]

def test_text_is_capped_at_one_moonlight_packet(inp, x):
    feed(inp, op="text", text="a" * 40)
    assert len(x.calls) == 2 * screen_input.MAX_TEXT

def test_text_that_is_not_a_string_is_ignored(inp, x):
    feed(inp, op="text", text=7)
    assert x.calls == []


def test_text_releases_a_shift_the_pad_holds_and_presses_it_again(inp, x):
    # A Shift held from a key op would upper-case a lower-case character, so it
    # goes up around the press and back down after it (the review's M4).
    feed(inp, op="key", vk=0x10, down=True)  # VK_SHIFT
    assert x.calls == [("key", 50, True)]
    x.calls.clear()
    feed(inp, op="text", text="a")
    assert x.calls == [("key", 50, False), ("key", 38, True), ("key", 38, False),
                       ("key", 50, True)]


def test_text_lifts_a_held_right_shift_too(inp, x):
    # Shift_R has its own keycode, so comparing with Shift_L alone let a hardware
    # keyboard's right Shift upper-case typed text (the review's m3).
    feed(inp, op="key", vk=0xA1, down=True)  # VK_RSHIFT
    assert x.calls == [("key", 62, True)]
    x.calls.clear()
    feed(inp, op="text", text="a")
    assert x.calls == [("key", 62, False), ("key", 38, True), ("key", 38, False),
                       ("key", 62, True)]


def test_a_spare_character_lifts_a_held_shift_too(x, clock):
    # A spare keycode mapped to "ø" is one keysym at level 0, but Shift gives its
    # capital: with Shift still down the app would get "Ø" (the review's m3).
    inp = make(x, clock=clock, sleep=clock.sleep)
    feed(inp, op="key", vk=0x10, down=True, dev="pad")
    x.calls.clear()
    feed(inp, op="text", text="\u00f8", dev="pad")
    assert x.calls == [("remap", 200, (0xF8,)), ("key", 50, False),
                       ("key", 200, True), ("key", 200, False), ("key", 50, True)]


def test_a_character_on_a_second_group_goes_through_a_spare_keycode(x, clock):
    # "ø" is the third level of its key here (a group a plain shift cannot reach),
    # so typing it as the level-0 symbol would be wrong (the review's M4).
    x.keymap[90] = (0x6F, 0x4F, 0xF8, 0xD8)
    for keysym in x.keymap[90]:
        x.codes[keysym] = 90
    inp = make(x, clock=clock)
    feed(inp, op="text", text="\u00f8")
    assert x.calls == [("remap", 200, (0xF8,)), ("key", 200, True), ("key", 200, False)]


# The dead keys, below the spare pool: grave 192, acute 191, circumflex 190,
# tilde 189, diaeresis 188, cedilla 187.

def test_start_maps_one_dead_key_per_mark_below_the_spare_pool(x):
    screen_input.Input(x)
    assert x.calls == [("remap", 192, (0xFE50,)), ("remap", 191, (0xFE51,)),
                       ("remap", 190, (0xFE52,)), ("remap", 189, (0xFE53,)),
                       ("remap", 188, (0xFE57,)), ("remap", 187, (0xFE5B,))]


def test_an_accented_letter_is_its_dead_key_then_the_letter(inp, x):
    # Chromium inserted nothing for "ã" on a spare keycode, but composes the
    # dead tilde and "a" (seen on the TV, 2026-11-27).
    feed(inp, op="text", text="\u00e3")
    assert x.calls == [("key", 189, True), ("key", 189, False),
                       ("key", 38, True), ("key", 38, False)]


def test_a_capital_takes_shift_on_the_letter_not_on_the_dead_key(inp, x):
    feed(inp, op="text", text="\u00c1")
    assert x.calls == [("key", 191, True), ("key", 191, False), ("key", 50, True),
                       ("key", 38, True), ("key", 38, False), ("key", 50, False)]


def test_a_dead_key_lifts_a_held_shift(inp, x):
    feed(inp, op="key", vk=0x10, down=True, dev="pad")
    x.calls.clear()
    feed(inp, op="text", text="\u00e1", dev="pad")
    assert x.calls == [("key", 50, False), ("key", 191, True), ("key", 191, False),
                       ("key", 38, True), ("key", 38, False), ("key", 50, True)]


def test_an_accented_letter_with_no_key_for_its_letter_takes_a_spare(inp, x):
    feed(inp, op="text", text="\u00e9")  # no "e" key on this keyboard
    assert x.calls == [("remap", 200, (0xE9,)), ("key", 200, True), ("key", 200, False)]


def test_a_dead_key_a_new_keymap_dropped_is_mapped_again(inp, x):
    del x.keymap[189]
    feed(inp, op="text", text="\u00e3")
    assert x.calls == [("remap", 189, (0xFE53,)), ("key", 189, True), ("key", 189, False),
                       ("key", 38, True), ("key", 38, False)]


def test_the_worker_tick_maps_dropped_dead_keys_before_anyone_types(x, clock):
    # Xwayland loaded a new keymap after the daemon started and wiped them.
    inp = make(x, clock=clock)
    del x.keymap[189]
    x.keymap[188] = (0x7A,)  # given away: left alone
    clock.now = 0.5
    inp.tick()
    assert x.calls == []
    clock.now = 1.0
    inp.tick()
    assert x.calls == [("remap", 189, (0xFE53,))]
    x.calls.clear()
    clock.now = 2.0
    inp.tick()
    assert x.calls == []


def test_a_dead_keycode_the_keymap_gave_away_is_left_alone(inp, x):
    x.keymap[189] = (0x7A,)
    feed(inp, op="text", text="\u00e3")
    assert x.calls == [("remap", 200, (0xE3,)), ("key", 200, True), ("key", 200, False)]


def test_dead_key_parts():
    assert screen_input.dead_key_parts("\u00e3") == ("\u0303", "a")
    assert screen_input.dead_key_parts("\u00c7") == ("\u0327", "C")
    assert screen_input.dead_key_parts("\u00fc") == ("\u0308", "u")
    assert screen_input.dead_key_parts("\u00f8") is None  # no decomposition
    assert screen_input.dead_key_parts("\u01ce") is None  # caron: no dead key mapped
    assert screen_input.dead_key_parts("a") is None


def test_the_key_table_has_the_iso_and_function_keys():
    # VK_OEM_102 (the "<>" key on ISO keyboards), Clear, and F13 to F24: a
    # hardware keyboard on a handheld sends these (the review's M5).
    assert screen_input.VK_KEYSYMS[0xE2] == "less"
    assert screen_input.VK_KEYSYMS[0x0C] == "Clear"
    assert screen_input.VK_KEYSYMS[0x7C] == "F13"
    assert screen_input.VK_KEYSYMS[0x87] == "F24"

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


def test_two_fingers_sideways_scroll_the_way_the_fingers_go(inp, x):
    # Fingers to the left move the content left, which is the view going right:
    # X's scroll right, button 7. The sign used to be the other way round (M2).
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    feed(inp, op="touch", id=2, event="down", x=0.5, y=0.6)
    x.calls.clear()
    feed(inp, op="touch", id=1, event="move", x=0.45, y=0.5)
    feed(inp, op="touch", id=2, event="move", x=0.45, y=0.6)
    assert x.calls == [("button", 7, True), ("button", 7, False)]


def test_a_gesture_ends_with_no_scroll_banked(inp, x):
    # A remainder from before must not complete the next notch (the review's M3).
    feed(inp, op="scroll", dy=100)
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.5)
    x.calls.clear()
    feed(inp, op="scroll", dy=20)
    assert x.calls == []


def test_a_second_down_for_a_finger_restarts_the_gesture(inp, x):
    # Clients reuse pointer ids. A down for a finger still held is a new gesture:
    # the old one lets go without a click, and the tap is at the new point (I1).
    feed(inp, op="touch", id=0, event="down", x=0.3, y=0.3)
    feed(inp, op="touch", id=0, event="move", x=0.3, y=0.5)  # a drag
    x.calls.clear()
    feed(inp, op="touch", id=0, event="down", x=0.8, y=0.8)
    assert x.calls == [("button", 1, False), ("move_abs", 1024, 576)]
    x.calls.clear()
    feed(inp, op="touch", id=0, event="up", x=0.8, y=0.8)
    assert x.calls == [("move_abs", 1024, 576), ("button", 1, True), ("button", 1, False)]


# --- touch modes: one-finger scroll in watch apps ---------------------------

def test_touch_mode_starts_as_drag(inp):
    assert inp.touch_mode == "drag"

def test_touch_mode_takes_scroll_and_drag_only(inp):
    feed(inp, op="touch-mode", mode="scroll")
    assert inp.touch_mode == "scroll"
    feed(inp, op="touch-mode", mode="swipe")
    assert inp.touch_mode == "scroll"  # ignored
    feed(inp, op="touch-mode", mode="drag")
    assert inp.touch_mode == "drag"

def test_a_touch_mode_datagram_is_never_dropped():
    assert not screen_input.droppable(b'{"op":"touch-mode","mode":"scroll"}')

def test_scroll_mode_one_finger_swipe_scrolls_and_never_presses(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    x.calls.clear()
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.45)  # 5% up: one notch down
    assert ("button", 1, True) not in x.calls
    assert ("button", 5, True) in x.calls

def test_scroll_mode_tap_is_a_click_at_the_landing_point(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    x.calls.clear()
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.5)
    assert x.calls == [("move_abs", 640, 360), ("button", 1, True), ("button", 1, False)]

def test_scroll_mode_hold_then_drag_presses_on_time(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    x.calls.clear(); clock.now += 0.41; inp.tick()
    assert x.calls == [("move_abs", 640, 360), ("button", 1, True)]
    x.calls.clear(); feed(inp, op="touch", id=1, event="move", x=0.7, y=0.5)
    assert x.calls == [("move_abs", 896, 360)]

def test_a_hold_then_lift_is_one_click(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    x.calls.clear(); clock.now += 0.41; inp.tick()
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.5)
    assert x.calls.count(("button", 1, True)) == 1
    assert x.calls.count(("button", 1, False)) == 1

def test_a_mode_change_applies_from_the_next_gesture(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)  # a gesture in drag mode
    feed(inp, op="touch-mode", mode="scroll")
    x.calls.clear()
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.6)  # past the slop: still a drag
    assert ("button", 1, True) in x.calls

def test_drag_mode_is_unchanged(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="drag")
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    x.calls.clear()
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.6)  # 72 px: past the slop
    assert x.calls == [("move_abs", 640, 360), ("button", 1, True), ("move_abs", 640, 432)]
    x.calls.clear()
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.7)
    assert x.calls == [("move_abs", 640, 504)]  # follows, still held
    x.calls.clear()
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.7)
    assert x.calls == [("button", 1, False)]

def test_scroll_mode_two_fingers_still_scroll(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    feed(inp, op="touch", id=2, event="down", x=0.6, y=0.5)
    x.calls.clear()
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.45)
    feed(inp, op="touch", id=2, event="move", x=0.6, y=0.45)
    assert ("button", 1, True) not in x.calls
    assert ("button", 5, True) in x.calls

def test_scroll_mode_a_second_finger_lets_go_of_a_held_drag(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    clock.now += 0.41; inp.tick()
    x.calls.clear()
    feed(inp, op="touch", id=2, event="down", x=0.7, y=0.5)
    assert x.calls == [("button", 1, False)]


# --- pointer as a finger: Moonlight Android --------------------------------

def abs_down(inp, x=0.5, y=0.5, dev=None):
    """Moonlight Android's one-finger swipe: abs, then button 1 down."""
    extra = {} if dev is None else {"dev": dev}
    feed(inp, op="abs", x=x, y=y, **extra)
    feed(inp, op="button", button=1, down=True, **extra)


def test_scroll_mode_abs_swipe_scrolls_and_never_presses(x, clock):
    # Moonlight Android sends no touch ops: a swipe is abs moves with button 1
    # held. In scroll mode that stands in for a finger, so no button is held.
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    abs_down(inp)
    x.calls.clear()
    feed(inp, op="abs", x=0.5, y=0.45)  # 5% up: one notch down
    assert ("button", 1, True) not in x.calls
    assert ("button", 5, True) in x.calls
    feed(inp, op="button", button=1, down=False)


def test_scroll_mode_abs_tap_clicks_at_the_landing_point(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    abs_down(inp)
    x.calls.clear()
    feed(inp, op="button", button=1, down=False)
    assert x.calls == [("move_abs", 640, 360), ("button", 1, True), ("button", 1, False)]


def test_scroll_mode_abs_hold_then_move_drags(x, clock):
    # A slider is grabbed by holding still, exactly as with a real finger.
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    abs_down(inp)
    x.calls.clear(); clock.now += 0.41; inp.tick()
    assert x.calls == [("move_abs", 640, 360), ("button", 1, True)]
    x.calls.clear(); feed(inp, op="abs", x=0.7, y=0.5)
    assert x.calls == [("move_abs", 896, 360)]
    feed(inp, op="button", button=1, down=False)


def test_a_relative_pointer_keeps_its_button_in_scroll_mode(x, clock):
    # A laptop mouse, or Moonlight's trackpad mode: rel means a real pointer, so
    # its button stays a button even in a watch app.
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    feed(inp, op="rel", dx=5, dy=0)
    x.calls.clear()
    feed(inp, op="button", button=1, down=True)
    feed(inp, op="rel", dx=5, dy=0)
    feed(inp, op="button", button=1, down=False)
    assert x.calls == [("button", 1, True), ("move_rel", 5, 0), ("button", 1, False)]


def test_an_absolute_pointer_in_drag_mode_is_unchanged(x, clock):
    # Games keep the plain held button, whatever the pointer kind.
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="drag")
    abs_down(inp)
    x.calls.clear()
    feed(inp, op="abs", x=0.5, y=0.6)
    feed(inp, op="button", button=1, down=False)
    assert x.calls == [("move_abs", 640, 432), ("button", 1, False)]


def test_release_ends_a_pointer_finger(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    abs_down(inp)
    feed(inp, op="abs", x=0.5, y=0.6)  # a scroll
    x.calls.clear()
    feed(inp, op="release")
    assert not any(call == ("button", 1, True) for call in x.calls)
    # The finger is gone: a later abs is a plain move, and a button up is not
    # sent because the press never reached X.
    x.calls.clear()
    feed(inp, op="abs", x=0.2, y=0.2)
    feed(inp, op="button", button=1, down=False)
    assert x.calls == [("move_abs", 256, 144)]


def test_release_lets_go_of_a_pointer_finger_drag(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    abs_down(inp)
    clock.now += 0.41; inp.tick()  # the hold: the button is really down now
    x.calls.clear()
    feed(inp, op="release")
    assert ("button", 1, False) in x.calls


def test_a_pointer_swipe_glides_like_a_finger(x, clock):
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    abs_down(inp)
    for step in range(3):
        clock.now += 0.01
        feed(inp, op="abs", x=0.5, y=0.5 - 0.05 * (step + 1))
    feed(inp, op="button", button=1, down=False)
    x.calls.clear()
    for _ in range(5):
        clock.now += screen_input.GLIDE_STEP_S
        inp.tick()
    assert any(call == ("button", 5, True) for call in x.calls)


def test_two_devices_keep_their_own_pointer_fingers(x, clock):
    # A release of one device must not end the other's pointer-finger.
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    abs_down(inp, dev="phone")
    abs_down(inp, dev="handheld")
    feed(inp, op="release", dev="phone")
    x.calls.clear()
    feed(inp, op="abs", x=0.5, y=0.45, dev="handheld")
    assert ("button", 5, True) in x.calls
    assert ("button", 1, True) not in x.calls


def test_drag_mode_never_fires_the_hold_on_a_tick(x, clock):
    # Drag mode has no hold timer: a still finger is neither a click nor a drag
    # until the finger moves or lifts.
    inp = make(x, clock=clock)
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    x.calls.clear()
    clock.now += screen_input.HOLD_S + 0.01
    inp.tick()
    assert ("button", 1, True) not in x.calls


def test_a_scroll_that_already_started_is_never_pressed_by_a_tick(x, clock):
    # Once the movement crossed the slop the gesture is a scroll; the hold timer
    # must not turn it into a drag afterwards.
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.4)
    x.calls.clear()
    clock.now += screen_input.HOLD_S + 0.01
    inp.tick()
    assert ("button", 1, True) not in x.calls


# --- glide: a swipe keeps scrolling after the lift -------------------------

def swipe(inp, clock, *, rest=0.0):
    """A one-finger scroll-mode swipe: down, three moves 10 ms apart 5% up each,
    then the up, after `rest` seconds with the finger still."""
    feed(inp, op="touch-mode", mode="scroll")
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    for step in range(3):
        clock.now += 0.01
        feed(inp, op="touch", id=1, event="move", x=0.5, y=0.5 - 0.05 * (step + 1))
    clock.now += rest
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.35)


def test_a_fast_swipe_glides_after_the_lift(x, clock):
    inp = make(x, clock=clock)
    swipe(inp, clock)
    start = clock.now
    halves = [0, 0]
    for step in range(50):
        clock.now = start + (step + 1) * screen_input.GLIDE_STEP_S
        x.calls.clear()
        inp.tick()
        presses = sum(1 for call in x.calls if call == ("button", 5, True))
        halves[0 if clock.now - start < screen_input.GLIDE_MAX_S / 2 else 1] += presses
    # Notches keep coming, and fewer of them per second as the glide slows.
    assert halves[0] > 0 and halves[1] > 0
    assert halves[0] > halves[1]
    # Nothing at or after the glide's longest life.
    x.calls.clear()
    clock.now = start + screen_input.GLIDE_MAX_S
    inp.tick()
    clock.now = start + screen_input.GLIDE_MAX_S + 1.0
    inp.tick()
    assert not any(call == ("button", 5, True) for call in x.calls)


def test_a_slow_lift_does_not_glide(x, clock):
    inp = make(x, clock=clock)
    swipe(inp, clock, rest=0.2)
    x.calls.clear()
    for _ in range(20):
        clock.now += screen_input.GLIDE_STEP_S
        inp.tick()
    assert not any(call[0] == "button" for call in x.calls)


def test_bunched_moves_cannot_fling_the_page(x, clock):
    # A busy worker or Wi-Fi aggregation can hand the moves over together, so the
    # span between the samples the worker processed is far shorter than the finger
    # actually took. The speed is floored and capped, so one flick stays a page or
    # two of notches rather than running to the bottom of the list.
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    clock.now += 0.01
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.45)
    clock.now += 0.001
    # Two moves at the same clock time: a span of 1 ms for 72 px of movement.
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.40)
    feed(inp, op="touch", id=1, event="move", x=0.5, y=0.35)
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.35)
    x.calls.clear()
    start = clock.now
    for step in range(50):
        clock.now = start + (step + 1) * screen_input.GLIDE_STEP_S
        inp.tick()
    notches = sum(1 for call in x.calls
                  if call in (("button", 4, True), ("button", 5, True)))
    cap = (screen_input.GLIDE_MAX_SPEED * screen_input.GLIDE_HALF_LIFE_S
           / math.log(2)
           * (1 - 2 ** (-screen_input.GLIDE_MAX_S / screen_input.GLIDE_HALF_LIFE_S)))
    assert 0 < notches <= cap + 1


def test_a_finger_landing_stops_the_glide(x, clock):
    inp = make(x, clock=clock)
    swipe(inp, clock)
    for _ in range(5):
        clock.now += screen_input.GLIDE_STEP_S
        inp.tick()
    feed(inp, op="touch", id=1, event="down", x=0.2, y=0.2)
    x.calls.clear()
    for _ in range(10):
        clock.now += screen_input.GLIDE_STEP_S
        inp.tick()
    assert not any(call[0] == "button" for call in x.calls)
    x.calls.clear()
    feed(inp, op="touch", id=1, event="up", x=0.2, y=0.2)
    assert x.calls == [("move_abs", 256, 144), ("button", 1, True), ("button", 1, False)]


def test_a_tap_after_a_glide_is_still_a_click(x, clock):
    inp = make(x, clock=clock)
    swipe(inp, clock)
    start = clock.now
    clock.now = start + screen_input.GLIDE_MAX_S
    inp.tick()  # the glide stops and drops its remainder
    clock.now += screen_input.GLIDE_STEP_S
    inp.tick()
    x.calls.clear()
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.5)
    assert x.calls == [("move_abs", 640, 360), ("move_abs", 640, 360),
                       ("button", 1, True), ("button", 1, False)]


def test_a_changed_mode_stops_the_glide(x, clock):
    inp = make(x, clock=clock)
    swipe(inp, clock)
    for _ in range(5):
        clock.now += screen_input.GLIDE_STEP_S
        inp.tick()
    feed(inp, op="touch-mode", mode="drag")
    x.calls.clear()
    for _ in range(20):
        clock.now += screen_input.GLIDE_STEP_S
        inp.tick()
    assert not any(call[0] == "button" for call in x.calls)


def test_an_unchanged_mode_keeps_the_glide(x, clock):
    inp = make(x, clock=clock)
    swipe(inp, clock)
    for _ in range(5):
        clock.now += screen_input.GLIDE_STEP_S
        inp.tick()
    feed(inp, op="touch-mode", mode="scroll")
    x.calls.clear()
    for _ in range(20):
        clock.now += screen_input.GLIDE_STEP_S
        inp.tick()
    assert any(call == ("button", 5, True) for call in x.calls)


def test_wait_is_short_only_while_something_is_due(x, clock):
    inp = make(x, clock=clock)
    assert inp.wait_s() == screen_input.WORKER_TICK_S
    feed(inp, op="touch-mode", mode="scroll")
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5)
    assert inp.wait_s() == screen_input.GLIDE_STEP_S
    clock.now += 0.41
    inp.tick()  # the hold fires
    assert inp.wait_s() == screen_input.WORKER_TICK_S
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.5)
    # A fast swipe leaves a glide waiting for its next step.
    swipe(inp, clock)
    assert inp.wait_s() == screen_input.GLIDE_STEP_S
    clock.now += screen_input.GLIDE_MAX_S
    inp.tick()
    assert inp.wait_s() == screen_input.WORKER_TICK_S

# --- one screen, two devices -------------------------------------------------

def test_two_devices_keep_their_own_fingers(inp, x):
    # Both send pointer id 0. Without a device id the second finger would be a
    # move of the first (the review's M1).
    feed(inp, op="touch", id=0, event="down", x=0.5, y=0.5, dev="handheld")
    feed(inp, op="touch", id=0, event="down", x=0.2, y=0.2, dev="phone")
    assert x.calls == [("move_abs", 640, 360), ("move_abs", 256, 144)]


def test_a_finger_on_another_device_stops_the_glide(x, clock):
    # The design says "as soon as any finger lands": with a phone and a handheld
    # on one screen, a tap on one must stop the other's glide, or the glide keeps
    # sending notches into the new tap or a slider being held.
    inp = make(x, clock=clock)
    feed(inp, op="touch-mode", mode="scroll")
    feed(inp, op="touch", id=1, event="down", x=0.5, y=0.5, dev="handheld")
    for step in range(3):
        clock.now += 0.01
        feed(inp, op="touch", id=1, event="move", x=0.5, y=0.5 - 0.05 * (step + 1),
             dev="handheld")
    feed(inp, op="touch", id=1, event="up", x=0.5, y=0.35, dev="handheld")
    for _ in range(3):
        clock.now += screen_input.GLIDE_STEP_S
        inp.tick()
    # The handheld's glide is running; a finger on the phone ends it.
    feed(inp, op="touch", id=1, event="down", x=0.2, y=0.2, dev="phone")
    x.calls.clear()
    for _ in range(10):
        clock.now += screen_input.GLIDE_STEP_S
        inp.tick()
    assert not any(call[0] == "button" for call in x.calls)


def test_one_device_leaving_keeps_the_others_key_and_drag(inp, x):
    feed(inp, op="key", vk=0x41, down=True, dev="handheld")
    feed(inp, op="touch", id=0, event="down", x=0.5, y=0.5, dev="phone")
    feed(inp, op="touch", id=0, event="move", x=0.5, y=0.6, dev="phone")
    x.calls.clear()
    feed(inp, op="release", dev="handheld")
    assert x.calls == [("key", 38, False)]  # the key, and not the phone's button
    x.calls.clear()
    feed(inp, op="touch", id=0, event="up", x=0.5, y=0.6, dev="phone")
    assert x.calls == [("button", 1, False)]


def test_a_devices_scroll_remainder_is_its_own(inp, x):
    feed(inp, op="scroll", dy=100, dev="handheld")
    feed(inp, op="scroll", dy=100, dev="phone")
    assert x.calls == []  # two halves must not add up to one notch
    feed(inp, op="scroll", dy=20, dev="phone")
    assert x.calls == [("button", 4, True), ("button", 4, False)]
    feed(inp, op="scroll", dy=-120, dev="phone")
    assert x.calls[-2:] == [("button", 5, True), ("button", 5, False)]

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


def test_the_screen_size_is_read_again_on_a_point(x, clock):
    # A TV mode change moves every fraction if the size is kept from the start
    # (the review's M7). Once a second is enough.
    inp = make(x, clock=clock)
    feed(inp, op="abs", x=0.5, y=0.5)
    assert x.calls == [("move_abs", 640, 360)]
    x.width, x.height = 1920, 1080
    clock.now = 0.5
    feed(inp, op="abs", x=0.5, y=0.5)
    assert x.calls[-1] == ("move_abs", 640, 360)  # not yet
    clock.now = 1.0
    feed(inp, op="abs", x=0.5, y=0.5)
    assert x.calls[-1] == ("move_abs", 960, 540)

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
            daemon = screen_input.Daemon(make(FakeX()))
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
        daemon = screen_input.Daemon(make(FakeX()))
        assert daemon.handle(text) is False  # truncated: not JSON any more
    finally:
        sock.close()

def test_the_reader_empties_the_socket_into_a_queue(tmp_path):
    # The kernel refuses a send once ten datagrams wait, so recv must never wait
    # for the X work: the reader only queues, the worker applies (the review's I1).
    import threading
    path = tmp_path / "input.sock"
    sock = screen_input.bind(path)
    inp = make(FakeX())
    daemon = screen_input.Daemon(inp)
    reader = threading.Thread(target=daemon.read_forever, args=(sock,), daemon=True)
    reader.start()
    sender = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        deadline = 2.0
        sent = 0
        for step in range(20):
            try:
                sender.sendto(json.dumps({"op": "abs", "x": 0.5, "y": 0.5}).encode(), str(path))
                sent += 1
            except OSError:
                break
        while daemon.queue.qsize() < sent and deadline > 0:
            threading.Event().wait(0.01)
            deadline -= 0.01
        assert daemon.queue.qsize() == sent == 20
        # Nothing has been injected yet: the reader never touches X.
        assert inp.backend.calls == []
    finally:
        sender.close()
        sock.close()


def test_a_bad_datagram_is_still_one_line(tmp_path):
    daemon = screen_input.Daemon(make(FakeX()))
    daemon.queue.put(b"not json")
    daemon.queue.put(b"not json")
    assert daemon.handle(daemon.queue.get()) is False
    assert daemon.handle(daemon.queue.get()) is False
    assert daemon.reported == {"a datagram that is not JSON"}


def test_the_op_of_a_datagram_is_read_without_parsing_it():
    assert screen_input.op_kind(b'{"op":"rel","dx":1,"dy":2,"dev":"a"}') == "rel"
    assert screen_input.op_kind(b'{"op": "key", "vk": 65}') == "key"  # json.dumps' spacing
    assert screen_input.op_kind(b'{"text":"op"}') == ""  # nothing readable: state
    assert screen_input.op_kind(b"not json") == ""
    assert screen_input.op_kind(b'{"op":"text","text":"op"}') == "text"


def test_a_full_queue_drops_the_oldest_moves_and_never_a_held_key():
    # A stalled worker (Xwayland or Gamescope hung) must not collect a backlog of
    # stale input, and must never lose the button or key that is holding something
    # (the review's m4).
    ops = screen_input.OpQueue(limit=4)
    for dx in range(4):
        ops.put(f'{{"op":"rel","dx":{dx},"dy":0}}'.encode())
    assert ops.qsize() == 4
    ops.put(b'{"op":"button","button":1,"down":true}')
    assert ops.qsize() == 4
    assert ops.dropped == 1
    queued = [ops.get() for _ in range(4)]
    assert queued[0] == b'{"op":"rel","dx":1,"dy":0}'  # the oldest move went
    assert queued[-1] == b'{"op":"button","button":1,"down":true}'
    # A queue of state ops only keeps every one of them, in order.
    kept = screen_input.OpQueue(limit=2)
    kept.put(b'{"op":"key","vk":65,"down":true}')
    kept.put(b'{"op":"key","vk":65,"down":false}')
    assert kept.qsize() == 2
    assert [kept.get(), kept.get()] == [b'{"op":"key","vk":65,"down":true}',
                                        b'{"op":"key","vk":65,"down":false}']
    assert kept.dropped == 0
    # And an incoming move is the one to lose when everything waiting is state.
    kept.put(b'{"op":"button","button":1,"down":true}')
    kept.put(b'{"op":"key","vk":65,"down":true}')
    assert kept.qsize() == 2
    kept.put(b'{"op":"abs","x":0.5,"y":0.5}')
    assert kept.qsize() == 2 and kept.dropped == 1


def test_finger_moves_are_dropped_before_a_finger_going_up():
    # A finger's move carries its whole position, so a full queue may lose it; its
    # up may not, or the finger stays down in the app (the review's n1).
    move = b'{"op":"touch","id":0,"event":"move","x":0.5,"y":0.5,"dev":"a"}'
    up = b'{"op":"touch","id":0,"event":"up","x":0.5,"y":0.5,"dev":"a"}'
    assert screen_input.droppable(move)
    assert not screen_input.droppable(up)
    assert not screen_input.droppable(b'{"op":"touch","id":0,"event":"down","x":0,"y":0}')
    assert not screen_input.droppable(b'{"op":"text","text":"\\"event\\":\\"move\\""}')
    ops = screen_input.OpQueue(limit=3)
    for _ in range(3):
        ops.put(move)
    ops.put(up)  # would wait forever if moves counted as state
    assert ops.qsize() == 3 and ops.dropped == 1
    assert [ops.get() for _ in range(3)][-1] == up


def test_a_full_state_queue_makes_the_reader_wait_instead_of_dropping():
    # Nothing may be dropped, so put() waits for room; one take lets it through.
    import threading
    ops = screen_input.OpQueue(limit=1)
    ops.put(b'{"op":"button","button":1,"down":true}')
    started, done = threading.Event(), threading.Event()

    def reader():
        started.set()
        ops.put(b'{"op":"key","vk":65,"down":true}')
        done.set()

    threading.Thread(target=reader, daemon=True).start()
    assert started.wait(2.0)
    assert not done.wait(0.2)  # started, and still waiting for room
    assert ops.qsize() == 1 and ops.dropped == 0
    ops.get()
    assert done.wait(2.0)
    assert ops.qsize() == 1 and ops.dropped == 0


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


# --- an app's own display (Steam's nested Gamescope) -------------------------

class FakeScreen(FakeX):
    """The screen's display: FakeX plus the focused window's display property."""

    name = ":0"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.focused = None  # what the app in front names, or None
        self.asked = 0

    def focused_input_display(self):
        self.asked += 1
        return self.focused


class FakeInner(FakeX):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.alive = True
        self.closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def routed(clock, logged):
    screen = FakeScreen(width=1280, height=720)
    opened = {}

    def opener(name):
        if name == ":9":
            raise RuntimeError("no such display")
        opened[name] = FakeInner(width=1920, height=1080)
        return opened[name]

    router = screen_input.Router(screen, opener, clock=clock)
    return make(router), screen, opened, clock


def test_with_nothing_named_the_pointer_stays_on_the_screen(routed):
    inp, screen, opened, _ = routed
    feed(inp, op="abs", x=0.5, y=0.5)
    assert screen.calls == [("move_abs", 640, 360)]
    assert opened == {}


def test_a_touch_on_an_app_with_its_own_display_lands_there(routed):
    # Steam's nested Gamescope ignores absolute moves on the screen's display
    # (SDL relative mode): the tap has to go into its own Xwayland, scaled.
    inp, screen, opened, _ = routed
    screen.focused = ":1"
    feed(inp, op="touch", id=1, event="down", x=0.25, y=0.5)
    feed(inp, op="touch", id=1, event="up", x=0.25, y=0.5)
    inner = opened[":1"]
    assert ("move_abs", 480, 540) in inner.calls
    assert ("button", 1, True) in inner.calls and ("button", 1, False) in inner.calls
    assert not any(call[0] in ("move_abs", "button") for call in screen.calls)


def test_keys_stay_on_the_screen(routed):
    inp, screen, opened, _ = routed
    screen.focused = ":1"
    feed(inp, op="abs", x=0.5, y=0.5)
    feed(inp, op="key", vk=0x0D, down=True)
    assert ("key", 36, True) in screen.calls
    assert not any(call[0] == "key" for call in opened[":1"].calls)


def test_a_button_goes_up_where_it_went_down(routed):
    inp, screen, opened, clock = routed
    screen.focused = ":1"
    feed(inp, op="button", button=1, down=True)
    screen.focused = None
    clock.now += 1
    feed(inp, op="button", button=1, down=False)
    assert opened[":1"].calls == [("button", 1, True), ("button", 1, False)]
    assert not any(call[0] == "button" for call in screen.calls)


def test_the_window_in_front_is_asked_at_most_every_quarter_second(routed):
    inp, screen, _, clock = routed
    for _ in range(10):
        feed(inp, op="abs", x=0.5, y=0.5)
    assert screen.asked == 1
    clock.now += screen_input.FOCUS_CHECK_S
    feed(inp, op="abs", x=0.5, y=0.5)
    assert screen.asked == 2


@pytest.mark.parametrize("name", [":0", "host:1", ":1; rm", "", ":12345"])
def test_only_another_local_display_is_used(routed, name):
    inp, screen, opened, _ = routed
    screen.focused = name
    feed(inp, op="abs", x=0.5, y=0.5)
    assert opened == {} and screen.calls == [("move_abs", 640, 360)]


def test_a_display_that_will_not_open_is_logged_once(routed, logged):
    inp, screen, _, clock = routed
    screen.focused = ":9"
    for _ in range(3):
        feed(inp, op="abs", x=0.5, y=0.5)
        clock.now += 1
    assert screen.calls.count(("move_abs", 640, 360)) == 3
    assert sum("cannot open the app's display :9" in line for line in logged) == 1


def test_a_dead_app_display_is_closed_and_opened_again(routed):
    inp, screen, opened, clock = routed
    screen.focused = ":1"
    feed(inp, op="abs", x=0.5, y=0.5)
    first = opened[":1"]
    first.alive = False
    clock.now += 1
    feed(inp, op="abs", x=0.5, y=0.5)
    assert first.closed
    assert opened[":1"] is not first and ("move_abs", 960, 540) in opened[":1"].calls


def test_fit_letterboxes_a_wider_app_display():
    # A 4:3 device screen shows the 16:9 nested display with bars above and below.
    assert screen_input.fit(0, 0, (1024, 768), (1920, 1080)) == (0, 0)
    assert screen_input.fit(512, 384, (1024, 768), (1920, 1080)) == (960, 540)
    # In the top bar: clamped to the display's top edge.
    assert screen_input.fit(512, 10, (1024, 768), (1920, 1080)) == (960, 0)
