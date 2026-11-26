"""Host keyboards, mice and remotes (ADR 0038 part 1) with fakes: no evdev."""
import os
import socket
import time
from collections import namedtuple

import peripherals as p

Info = namedtuple("Info", "bustype vendor product version")
KEYBOARD = {p.EV_KEY: [1, 16, 28, 30, 42, 103]}
MOUSE = {p.EV_KEY: [p.BTN_LEFT, p.BTN_RIGHT], p.EV_REL: [p.REL_X, p.REL_Y, p.REL_WHEEL]}


def test_vk_table():
    assert p.KEY_VK[30] == ord("A") and p.KEY_VK[50] == ord("M") and p.KEY_VK[25] == ord("P")
    assert p.KEY_VK[2] == 0x31 and p.KEY_VK[11] == 0x30
    assert p.KEY_VK[59] == 0x70 and p.KEY_VK[88] == 0x7B and p.KEY_VK[194] == 0x87
    assert p.KEY_VK[p.KEY_BACK] == p.VK_ESCAPE and p.KEY_VK[0x209] == 0x39
    assert not set(p.VOLUME_KEYS) & set(p.KEY_VK)  # the TV's sound, never the app's


def test_kind_of():
    assert p.kind_of(KEYBOARD, p.BUS_USB, 0x046D) == (True, False)
    assert p.kind_of(MOUSE, p.BUS_BLUETOOTH, 0x046D) == (False, True)
    assert p.kind_of({**KEYBOARD, p.EV_REL: [0, 1]} | {p.EV_KEY: [1, p.BTN_LEFT]}, p.BUS_USB, 1) == (True, True)
    remote = {p.EV_KEY: [p.KEY_HOMEPAGE]}
    assert p.kind_of(remote, p.BUS_BLUETOOTH, 1) == (True, False)
    # A remote's consumer node often has only its volume keys.
    assert p.kind_of({p.EV_KEY: [113, 114, 115]}, p.BUS_BLUETOOTH, 1) == (True, False)


def test_kind_of_leaves_alone():
    assert p.kind_of({p.EV_KEY: [p.BTN_SOUTH, 1]}, p.BUS_USB, 1) is None  # a pad
    assert p.kind_of(KEYBOARD, 0x11, 1) is None  # PS/2: the machine's own console
    assert p.kind_of(KEYBOARD, p.BUS_USB, p.QEMU_VENDOR) is None  # a VM's tablet/keyboard
    assert p.kind_of(KEYBOARD, p.BUS_USB, 1, "Wolf keyboard") is None
    assert p.kind_of({p.EV_KEY: [p.BTN_SOUTH, 113]}, p.BUS_USB, 1) is None  # a pad with volume
    assert p.kind_of({p.EV_REL: [0, 1]}, p.BUS_USB, 1) is None  # motion with no button


def test_socket_for():
    assert p.socket_for("tv") == "/run/couchdogs-tv/input.sock"
    assert p.socket_for("d00ab") == "/run/couchdogs-screens/d00ab/run/input.sock"


class Rig:
    def __init__(self, mouse=True, hi_res=(False, False), typing=False, voice_press=None):
        self.sent, self.holds, self.volume, self.screen = [], [], [], "tv"
        self.picks, self.typing = [], typing
        self.pills = []
        self.dev = p.Peripheral(
            "host:event7", mouse, lambda: self.screen,
            lambda screen, msg: self.sent.append((screen, msg)) or True,
            self.holds.append, hi_res, self.volume.append,
            lambda screen: self.typing,
            lambda letters, index: self.picks.append((letters, index)),
            voice_press=voice_press or (lambda: True),
            pill=lambda screen, msg: self.pills.append((screen, msg)) or True,
            start=lambda fn: fn())

    def key(self, code, value, now=0.0):
        self.dev.event(p.EV_KEY, code, value, now)

    def keys(self):
        return [(m["vk"], m["down"]) for _, m in self.sent if m["op"] == "key"]

    def text(self):
        return "".join(m["text"] for _, m in self.sent if m["op"] == "text")

    def tap(self, code, now):
        self.key(code, 1, now)
        self.key(code, 0, now + 0.05)


def test_keys_go_to_the_screen():
    r = Rig()
    r.key(30, 1)
    r.key(30, 2)  # kernel repeat
    r.key(30, 0)
    assert r.keys() == [(0x41, True), (0x41, True), (0x41, False)]
    assert all(s == "tv" and m["dev"] == "host:event7" for s, m in r.sent)


def test_lone_escape_tap_goes_through():
    r = Rig()
    r.key(1, 1, 0.0)
    assert r.sent == []  # held back
    r.key(1, 0, 0.1)
    assert r.keys() == [(0x1B, True)]
    r.dev.tick(0.12)
    assert r.keys() == [(0x1B, True)]
    r.dev.tick(0.16)
    assert r.keys() == [(0x1B, True), (0x1B, False)]
    assert r.holds == []


def test_lone_escape_held_is_home():
    r = Rig()
    r.key(1, 1, 0.0)
    r.dev.tick(0.2)
    assert r.holds == ["hold_start"]
    r.key(1, 2, 0.5)  # repeats do not restart it
    r.dev.tick(1.01)
    assert r.holds == ["hold_start", "hold_home"]
    r.key(1, 0, 1.2)
    r.dev.tick(1.5)
    assert r.keys() == []  # the app never saw it


def test_escape_with_another_key_passes():
    r = Rig()
    r.key(42, 1, 0.0)  # shift
    r.key(1, 1, 0.01)
    r.key(1, 0, 0.05)
    assert r.keys() == [(0xA0, True), (0x1B, True), (0x1B, False)]
    r2 = Rig()
    r2.key(1, 1, 0.0)
    r2.dev.tick(0.2)
    r2.key(30, 1, 0.3)  # a key while the pill shows: Escape goes on first
    assert r2.holds == ["hold_start", "hold_cancel"]
    assert r2.keys() == [(0x1B, True), (0x41, True)]


def test_early_release_cancels_the_pill():
    r = Rig()
    r.key(1, 1, 0.0)
    r.dev.tick(0.3)
    r.key(1, 0, 0.4)
    assert r.holds == ["hold_start", "hold_cancel"]
    assert r.keys() == [(0x1B, True)]


def test_remote_home_and_back():
    r = Rig()
    r.key(p.KEY_HOMEPAGE, 1)
    r.key(p.KEY_HOMEPAGE, 0)
    assert r.holds == ["hold_home"] and r.sent == []
    r.key(p.KEY_BACK, 1, 1.0)
    r.dev.tick(1.2)
    r.dev.tick(2.1)
    assert r.holds == ["hold_home", "hold_start", "hold_home"]


def test_voice_command_key_reaches_no_app():
    # A remote's mic key is the voice service's, not the app's: padd grabs the
    # node but must not turn it into a Windows key.
    r = Rig()
    assert p.KEY_VOICECOMMAND == 582
    r.key(p.KEY_VOICECOMMAND, 1)
    r.key(p.KEY_VOICECOMMAND, 0)
    assert r.sent == [] and r.holds == []


def test_voice_key_is_handed_to_the_voice_service_once():
    # The BPR3S never sends START_SEARCH: the key press is the trigger.
    presses = []
    r = Rig(voice_press=lambda: presses.append(1) or True)
    r.key(p.KEY_VOICECOMMAND, 1)
    r.key(p.KEY_VOICECOMMAND, 0)
    assert presses == [1] and r.pills == []


def test_voice_press_not_taken_says_unavailable():
    # Voice down or no ATVV remote: the service cannot say so, padd's pill does.
    down = Rig(voice_press=lambda: False)
    down.key(p.KEY_VOICECOMMAND, 1)
    down.key(p.KEY_VOICECOMMAND, 0)
    assert down.pills == [("tv", {"op": "toast", "text": "Voice isn't available",
                                 "seconds": 4})]
    assert down.sent == [] and down.holds == []


def test_voice_press_posts_the_address():
    import json as _json

    class Reply:
        def __init__(self, body):
            self.body = body

        def read(self):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def taken(request, timeout):
        assert request.full_url == "http://voice:8995/press" and timeout == 1.0
        assert request.get_method() == "POST"
        assert _json.loads(request.data) == {"address": "AA:BB"}
        return Reply(b'{"taken": true}')

    assert p.voice_press("http://voice:8995", "AA:BB", taken) is True
    assert p.voice_press("http://voice:8995", "", lambda r, timeout: Reply(b'{"taken": false}')) is False

    def refused(request, timeout):
        raise OSError("refused")

    assert p.voice_press("http://voice:8995", "AA:BB", refused) is False


def test_volume_keys_go_to_the_tv_s_sound_not_the_app():
    r = Rig()
    r.screen = "d00ab"  # the TV shows a device: its sound still plays on the TV
    r.key(p.KEY_VOLUMEUP, 1, 0.0)
    r.key(p.KEY_VOLUMEUP, 2, 0.05)  # the kernel's repeats, throttled
    r.key(p.KEY_VOLUMEUP, 2, 0.10)
    r.key(p.KEY_VOLUMEUP, 2, 0.16)
    r.key(p.KEY_VOLUMEUP, 0, 0.2)
    r.key(p.KEY_MUTE, 1, 1.0)
    r.key(p.KEY_MUTE, 2, 1.5)  # a held mute flips once
    r.key(p.KEY_VOLUMEDOWN, 1, 2.0)
    assert r.volume == ["up", "up", "mute", "down"]
    assert r.sent == [] and r.holds == []


def test_volume_worker_posts_and_never_blocks():
    import threading
    got, gate = [], threading.Event()

    def post(url, body):
        gate.wait(5)
        got.append((url, body))
        return True
    v = p.Volume("http://runner:8980/", post)
    for _ in range(20):  # a stuck runner: the reader thread never waits
        v.change("up")
    gate.set()
    deadline = time.monotonic() + 5
    while len(got) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert got[0] == ("http://runner:8980/volume", {"change": "up"})
    assert len(got) <= 5  # the queue's 4 and the one in hand


def test_mouse_motion_is_summed_per_report():
    r = Rig()
    r.dev.event(p.EV_REL, p.REL_X, 3, 0)
    r.dev.event(p.EV_REL, p.REL_X, 2, 0)
    r.dev.event(p.EV_REL, p.REL_Y, -1, 0)
    assert r.sent == []
    r.dev.event(p.EV_SYN, p.SYN_REPORT, 0, 0)
    assert r.sent == [("tv", {"op": "rel", "dx": 5, "dy": -1, "dev": "host:event7"})]


def test_buttons_flush_motion_first():
    r = Rig()
    r.dev.event(p.EV_REL, p.REL_X, 4, 0)
    r.key(p.BTN_RIGHT, 1)
    assert [m["op"] for _, m in r.sent] == ["rel", "button"]
    assert r.sent[1][1]["button"] == 3 and r.sent[1][1]["down"] is True


def test_wheel_low_and_hi_res():
    r = Rig()
    r.dev.event(p.EV_REL, p.REL_WHEEL, -1, 0)
    r.dev.event(p.EV_REL, p.REL_HWHEEL, 1, 0)
    r.dev.event(p.EV_SYN, p.SYN_REPORT, 0, 0)
    assert [m for _, m in r.sent] == [{"op": "scroll", "dy": -120, "dev": "host:event7"},
                                      {"op": "hscroll", "dx": 120, "dev": "host:event7"}]
    h = Rig(hi_res=(True, False))
    h.dev.event(p.EV_REL, p.REL_WHEEL, 1, 0)  # ignored: hi-res counts it
    h.dev.event(p.EV_REL, p.REL_WHEEL_HI_RES, 60, 0)
    h.dev.event(p.EV_SYN, p.SYN_REPORT, 0, 0)
    assert [m["dy"] for _, m in h.sent] == [60]


def test_keyboard_only_node_ignores_rel():
    r = Rig(mouse=False)
    r.dev.event(p.EV_REL, p.REL_X, 4, 0)
    r.key(p.BTN_LEFT, 1)
    r.dev.event(p.EV_SYN, p.SYN_REPORT, 0, 0)
    assert r.sent == []


def test_target_change_releases_the_old_screen():
    r = Rig()
    r.key(30, 1)
    r.screen = "d00ab"
    r.key(30, 0)
    assert r.sent[1] == ("tv", {"op": "release", "dev": "host:event7"})
    assert r.sent[2][0] == "d00ab"


def test_gone_releases_and_cancels():
    r = Rig()
    r.key(30, 1)
    r.key(30, 0)
    r.key(1, 1, 0.0)
    r.dev.tick(0.2)
    r.dev.gone()
    assert r.holds == ["hold_start", "hold_cancel"]
    assert r.sent[-1] == ("tv", {"op": "release", "dev": "host:event7"})


def test_sender_never_raises(tmp_path, capsys):
    t = [0.0]
    s = p.Sender(lambda screen: str(tmp_path / screen), clock=lambda: t[0])
    assert s.send("tv", {"op": "key"}) is False
    assert s.send("tv", {"op": "key"}) is False
    assert capsys.readouterr().out.count("not taken") == 1  # rate-limited
    path = tmp_path / "tv"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as server:
        server.bind(str(path))
        assert s.send("tv", {"op": "rel", "dx": 1}) is True
        assert server.recv(100) == b'{"op":"rel","dx":1}'


class FakeDevice:
    def __init__(self, caps, bus=p.BUS_USB, vendor=0x046D, name="Kbd", uniq="", phys=""):
        self.caps, self.info, self.name = caps, Info(bus, vendor, 1, 1), name
        self.uniq, self.phys = uniq, phys
        self.grabbed = self.closed = False

    def capabilities(self, absinfo=False):
        return self.caps

    def grab(self):
        self.grabbed = True

    def close(self):
        self.closed = True


class FakeRouter:
    def __init__(self):
        self.holds = []

    def input_screen(self, home):
        return "tv"

    def typing_on(self, screen):
        return False

    def key_hold(self, device, action):
        self.holds.append((device, action))


def test_scan_takes_keyboards_and_skips_the_rest():
    devices = {"/dev/input/event1": FakeDevice(KEYBOARD),
               "/dev/input/event2": FakeDevice(KEYBOARD, bus=0x11),
               "/dev/input/event3": FakeDevice({p.EV_KEY: [p.BTN_SOUTH]})}
    started, opened = [], []

    def open_device(path):
        opened.append(path)
        return devices[path]

    ps = p.Peripherals(FakeRouter(), sender=p.Sender(lambda s: "/nonexistent"), tv=True,
                       open_device=open_device, list_nodes=lambda: sorted(devices),
                       start_reader=started.append)
    ps.scan()
    ps.scan()  # skipped and taken nodes are not opened again
    assert started == ["/dev/input/event1"]
    assert opened == sorted(devices)
    assert devices["/dev/input/event1"].grabbed
    assert devices["/dev/input/event2"].closed and not devices["/dev/input/event2"].grabbed


def test_no_tv_takes_nothing():
    ps = p.Peripherals(FakeRouter(), tv=False, open_device=lambda path: 1 / 0,
                       list_nodes=lambda: ["/dev/input/event1"])
    ps.scan()


def test_router_input_screen():
    from router import Router
    r = Router(lambda *a: None, lambda *a: None, lambda *a: None, lambda *a: None)
    assert r.input_screen("tv") == "tv"
    assert os.path.basename(p.socket_for(r.input_screen("tv"))) == "input.sock"


KEY_2, KEY_3, KEY_7, KEY_0, KEY_ENTER = 3, 4, 8, 11, 28


def test_multi_tap_cycles_and_a_pause_types():
    r = Rig(typing=True)
    r.tap(KEY_2, 0.0)
    r.tap(KEY_2, 0.3)
    assert r.picks == [("abc2", 0), ("abc2", 1)]
    r.dev.tick(1.0)  # 0.65 s after the key came up
    assert r.text() == "" and r.keys() == []
    r.dev.tick(1.4)
    assert r.text() == "b"
    r.dev.tick(3.0)
    assert r.text() == "b"


def test_multi_tap_wraps_and_another_digit_types_at_once():
    r = Rig(typing=True)
    for i in range(5):
        r.tap(KEY_2, i * 0.2)
    assert r.picks[-1] == ("abc2", 0)  # a b c 2 a
    r.tap(KEY_3, 1.0)
    assert r.text() == "a"
    assert r.picks[-1] == ("def3", 0)
    r.tap(KEY_0, 1.2)
    r.dev.tick(2.5)
    assert r.text() == "ad "


def test_another_key_types_the_shown_letter_first():
    r = Rig(typing=True)
    r.tap(KEY_7, 0.0)
    r.key(KEY_ENTER, 1, 0.2)
    assert [m["op"] for _, m in r.sent] == ["text", "key"]
    assert r.text() == "p" and r.keys() == [(0x0D, True)]


def test_holding_a_digit_types_the_digit():
    r = Rig(typing=True)
    r.tap(KEY_2, 0.0)
    r.key(KEY_2, 1, 0.2)
    r.key(KEY_2, 2, 0.5)  # kernel repeat: no extra tap
    r.dev.tick(0.9)
    assert r.text() == ""
    r.dev.tick(1.0)
    assert r.text() == "2" and r.picks[-1] == ("abc2", 3)
    r.dev.tick(1.5)
    r.key(KEY_2, 0, 1.6)
    r.dev.tick(5.0)
    assert r.text() == "2" and r.keys() == []  # nor its release as a key


def test_digits_are_keys_where_letters_are_not_wanted():
    r = Rig(typing=False)  # a home or the viewer in front
    r.tap(KEY_2, 0.0)
    r.dev.tick(2.0)
    assert r.keys() == [(0x32, True), (0x32, False)] and r.picks == [] and r.text() == ""


def test_a_keyboard_types_its_own_digits():
    r = Rig(typing=True)
    r.tap(30, 0.0)  # A: this node is a keyboard
    r.tap(KEY_2, 0.2)
    r.dev.tick(2.0)
    assert r.keys() == [(0x41, True), (0x41, False), (0x32, True), (0x32, False)]
    assert r.picks == []


def test_a_digit_down_when_typing_starts_stays_a_key():
    r = Rig(typing=False)
    r.key(KEY_2, 1, 0.0)
    r.typing = True
    r.key(KEY_2, 2, 0.4)
    r.key(KEY_2, 0, 0.5)
    assert r.keys() == [(0x32, True), (0x32, True), (0x32, False)] and r.picks == []


def test_numeric_keys_of_a_remote_count_too():
    r = Rig(typing=True)
    r.tap(0x209, 0.0)  # KEY_NUMERIC_9
    r.dev.tick(2.0)
    assert r.text() == "w"


def test_gone_drops_a_half_typed_letter():
    r = Rig(typing=True)
    r.key(KEY_2, 1, 0.0)
    r.dev.gone()
    r.dev.tick(5.0)
    assert r.text() == ""


def test_peripherals_send_the_pick_to_the_tv_pill():
    got = []
    pill = p.Sender(lambda screen: "/nonexistent")
    pill.send = lambda screen, msg: got.append((screen, msg)) or True
    ps = p.Peripherals(FakeRouter(), sender=p.Sender(lambda s: "/nonexistent"), pill_sender=pill,
                       tv=True, list_nodes=lambda: [])
    ps._pick("abc2", 1)
    assert got == [("tv", {"op": "pick", "letters": "abc2", "index": 1, "seconds": p.MULTI_TAP_S})]


def test_router_typing_on():
    from router import VIEWER, Router
    r = Router(lambda *a: None, lambda *a: None, lambda *a: None, lambda *a: None)
    assert not r.typing_on("tv")
    r.set_front("tv", "couchdogs-tv-shell", "short")
    assert not r.typing_on("tv")
    r.set_front("tv", VIEWER, "short")
    assert not r.typing_on("tv")
    r.set_front("tv", "couchdogs-tv-vacuumtube", "short")
    assert r.typing_on("tv")


def test_input_kind():
    assert p.input_kind(KEYBOARD, True, False) == "keyboard"
    assert p.input_kind({p.EV_KEY: [103, 108, 28, 1]}, True, False) == "remote"  # arrows, OK, Back
    assert p.input_kind(MOUSE, False, True) == "mouse"


def test_air_mouse_ok_is_enter():
    r = Rig()
    r.dev.ok_click = lambda: True
    r.dev.event(p.EV_REL, p.REL_X, -9, 0)
    r.key(p.BTN_LEFT, 1, 0.0)
    r.key(p.BTN_LEFT, 0, 0.1)
    assert [m["op"] for _, m in r.sent][0] == "rel"
    assert r.keys() == [(0x0D, True), (0x0D, False)]
    assert not any(m["op"] == "button" for _, m in r.sent)


def test_device_ident():
    assert p.device_ident(FakeDevice({}, uniq="aa")) == "uniq:aa"
    assert p.device_ident(FakeDevice({}, phys="usb-1/input0")) == "phys:usb-1"
    assert p.device_ident(FakeDevice({})) == ""


def test_remote_pointer_found_by_its_key_node():
    remote_keys = {p.EV_KEY: [p.KEY_BACK, p.KEY_HOMEPAGE, 30]}
    pointer = {p.EV_KEY: [p.BTN_LEFT, p.BTN_RIGHT], p.EV_REL: [p.REL_X, p.REL_Y]}
    pc_keys = {p.EV_KEY: [28, 30]}
    devices = {"/dev/input/event1": FakeDevice(remote_keys, bus=p.BUS_BLUETOOTH, uniq="r"),
               "/dev/input/event2": FakeDevice(pointer, bus=p.BUS_BLUETOOTH, uniq="r"),
               "/dev/input/event3": FakeDevice(pc_keys, uniq="k"),
               "/dev/input/event4": FakeDevice(pointer, uniq="k")}
    ps = p.Peripherals(FakeRouter(), sender=p.Sender(lambda s: "/nonexistent"), tv=True,
                       open_device=devices.__getitem__, list_nodes=lambda: sorted(devices),
                       start_reader=lambda path: None)
    ps.scan()
    assert ps._is_remote_pointer("/dev/input/event2")
    assert not ps._is_remote_pointer("/dev/input/event4")
    assert ps._taken["/dev/input/event2"][1].ok_click()


def test_air_mouse_remote_shows_once_as_a_remote():
    # The BPR3S's key node has letters (a keyboard on its own) and its pointer
    # node a mouse: the indicator showed both. One device, one remote glyph.
    remote_keys = {p.EV_KEY: [p.KEY_BACK, p.KEY_HOMEPAGE, 30]}
    pointer = {p.EV_KEY: [p.BTN_LEFT, p.BTN_RIGHT], p.EV_REL: [p.REL_X, p.REL_Y]}
    pc_keys = {p.EV_KEY: [28, 30]}
    devices = {"/dev/input/event1": FakeDevice(remote_keys, bus=p.BUS_BLUETOOTH, uniq="r"),
               "/dev/input/event2": FakeDevice(pointer, bus=p.BUS_BLUETOOTH, uniq="r"),
               "/dev/input/event3": FakeDevice(pc_keys, uniq="k"),
               "/dev/input/event4": FakeDevice(pointer, uniq="k")}
    ps = p.Peripherals(FakeRouter(), sender=p.Sender(lambda s: "/nonexistent"), tv=True,
                       open_device=devices.__getitem__, list_nodes=lambda: sorted(devices),
                       start_reader=lambda path: None)
    ps.scan()
    assert ps.kinds() == ["remote", "keyboard", "mouse"]
