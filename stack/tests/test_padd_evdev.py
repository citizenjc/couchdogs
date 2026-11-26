"""padd's device side with fakes: the real evdev and inputtino modules are
never imported here (no /dev/uinput in CI)."""
import base64
import http.client
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request
from collections import namedtuple

import pytest

import padd
from dockerapi import DockerError
from hotplug import FAKE_UDEV
from router import (A, B, BACK, DPAD_DOWN, DPAD_LEFT, DPAD_RIGHT, DPAD_UP, HOME, LEFT_BUTTON,
                    LEFT_STICK, RIGHT_BUTTON, RIGHT_STICK, START, X, Y, PadState)

AbsInfo = namedtuple("AbsInfo", "value min max fuzz flat resolution")
STICK = (-32768, 32767)
TRIGGER = (0, 255)
HAT = (-1, 1)


class FakeDevice:
    """Enough of evdev.InputDevice for read_state: capabilities, keys, absinfo."""

    def __init__(self, keys=(), axes=None, pressed=(), ff=()):
        self.axes = dict(axes or {})  # code -> (min, max, value)
        self.keys = list(keys)
        self.pressed = list(pressed)
        self.ff = list(ff)
        self.uploads = []
        self.writes = []

    def capabilities(self, absinfo=True):
        caps = {padd.EV_KEY: self.keys, padd.EV_ABS: list(self.axes)}
        if self.ff:
            caps[padd.EV_FF] = self.ff
        return caps

    def active_keys(self):
        return list(self.pressed)

    def absinfo(self, code):
        lo, hi, value = self.axes[code]
        return AbsInfo(value, lo, hi, 0, 0, 0)

    def upload_effect(self, effect):
        self.uploads.append(effect)
        return 7

    def write(self, etype, code, value):
        self.writes.append((etype, code, value))


def xpad():
    """An xpad-style pad at rest: sticks on X/Y/RX/RY, triggers on Z/RZ, d-pad on the hat."""
    ranges = {padd.ABS_X: STICK, padd.ABS_Y: STICK, padd.ABS_RX: STICK, padd.ABS_RY: STICK,
              padd.ABS_Z: TRIGGER, padd.ABS_RZ: TRIGGER,
              padd.ABS_HAT0X: HAT, padd.ABS_HAT0Y: HAT}
    return {code: (lo, hi, 0) for code, (lo, hi) in ranges.items()}


def test_read_state_xpad_style():
    dev = FakeDevice(keys=[padd.BTN_SOUTH, padd.BTN_TL, padd.BTN_MODE],
                     pressed=[padd.BTN_SOUTH, padd.BTN_TL, padd.BTN_MODE],
                     axes={padd.ABS_X: (*STICK, 20000), padd.ABS_Y: (*STICK, -3000),
                                               padd.ABS_RX: (*STICK, -32768), padd.ABS_RY: (*STICK, -32768),
                                               padd.ABS_Z: (*TRIGGER, 128), padd.ABS_RZ: (*TRIGGER, 255),
                                               padd.ABS_HAT0X: (*HAT, -1), padd.ABS_HAT0Y: (*HAT, 1)})
    # Y is up-positive in PadState (inputtino writes ABS_Y = -y), so the
    # pad's up (-32768) is +32767 after the clamp.
    assert padd.read_state(dev) == PadState(buttons=A | LEFT_BUTTON | HOME | DPAD_LEFT | DPAD_DOWN,
                                            lt=128, rt=255, ls=(20000, 3000), rs=(-32768, 32767))


def test_read_state_at_rest_is_released():
    dev = FakeDevice(keys=[padd.BTN_SOUTH], axes=xpad())
    assert padd.read_state(dev) == PadState()


@pytest.mark.parametrize("code,bit", [
    ("BTN_SOUTH", A), ("BTN_EAST", B), ("BTN_NORTH", X), ("BTN_WEST", Y),
    ("BTN_TL", LEFT_BUTTON), ("BTN_TR", RIGHT_BUTTON), ("BTN_SELECT", BACK), ("BTN_START", START),
    ("BTN_MODE", HOME), ("BTN_THUMBL", LEFT_STICK), ("BTN_THUMBR", RIGHT_STICK),
    ("BTN_DPAD_UP", DPAD_UP), ("BTN_DPAD_DOWN", DPAD_DOWN), ("BTN_DPAD_LEFT", DPAD_LEFT),
    ("BTN_DPAD_RIGHT", DPAD_RIGHT),
])
def test_each_button(code, bit):
    c = getattr(padd, code)
    dev = FakeDevice(keys=[padd.BTN_SOUTH, c], pressed=[c], axes=xpad())
    assert padd.read_state(dev).buttons == bit


def test_hat_up_and_right():
    dev = FakeDevice(keys=[padd.BTN_SOUTH], axes=xpad() | {padd.ABS_HAT0X: (*HAT, 1), padd.ABS_HAT0Y: (*HAT, -1)})
    assert padd.read_state(dev).buttons == DPAD_UP | DPAD_RIGHT


def test_read_state_bluetooth_hid_style():
    # Xbox pads over Bluetooth without xpadneo (hid-microsoft): sticks
    # 0..65535 on X/Y and Z/RZ, triggers 0..1023 on BRAKE/GAS.
    full = (0, 65535)
    dev = FakeDevice(keys=[padd.BTN_SOUTH], axes={
        padd.ABS_X: (*full, 65535), padd.ABS_Y: (*full, 0),
        padd.ABS_Z: (*full, 32768), padd.ABS_RZ: (*full, 0),
        padd.ABS_BRAKE: (0, 1023, 1023), padd.ABS_GAS: (0, 1023, 0),
        padd.ABS_HAT0X: (*HAT, 0), padd.ABS_HAT0Y: (*HAT, 0)})
    assert padd.read_state(dev) == PadState(lt=255, rt=0, ls=(32767, 32767), rs=(0, 32767))


def test_digital_triggers_without_trigger_axes():
    dev = FakeDevice(keys=[padd.BTN_SOUTH, padd.BTN_TL2, padd.BTN_TR2], pressed=[padd.BTN_TR2],
                     axes={padd.ABS_X: (*STICK, 0), padd.ABS_Y: (*STICK, 0)})
    assert padd.read_state(dev) == PadState(lt=0, rt=255)


def test_axis_with_no_range_reads_as_rest():
    dev = FakeDevice(keys=[padd.BTN_SOUTH], axes={padd.ABS_X: (0, 0, 0), padd.ABS_Z: (5, 5, 5)})
    assert padd.read_state(dev) == PadState()


# -- discovery --

def make_sysfs(tmp_path, name, device_dir):
    target = tmp_path / device_dir
    target.mkdir(parents=True)
    link = tmp_path / "class" / "input" / name
    link.mkdir(parents=True)
    os.symlink(target, link / "device")


def test_virtual_sysfs_path_is_skipped(tmp_path):
    make_sysfs(tmp_path, "event30", "devices/virtual/input/input77")
    make_sysfs(tmp_path, "event5", "devices/pci0000:00/0000:00:14.0/usb1/1-2/1-2:1.0/input/input5")
    assert padd.is_physical("/dev/input/event30", str(tmp_path)) is False
    assert padd.is_physical("/dev/input/event5", str(tmp_path)) is True
    assert padd.is_physical("/dev/input/event9", str(tmp_path)) is False  # gone


def test_bluetooth_le_pad_under_uhid_is_physical(tmp_path):
    # BlueZ puts BLE pads (HID over GATT) on uhid, which sysfs files under
    # /devices/virtual/misc/uhid: those are real pads and must be taken.
    make_sysfs(tmp_path, "event7", "devices/virtual/misc/uhid/0005:045E:0B13.0001/input/input7")
    assert padd.is_physical("/dev/input/event7", str(tmp_path)) is True


def test_wolf_named_pad_is_skipped(tmp_path):
    # Wolf's pads for remote clients are uhid devices too, named "Wolf ...".
    make_sysfs(tmp_path, "event8", "devices/virtual/misc/uhid/0003:045E:02EA.0002/input/input8")
    dev = GrabDevice("/dev/input/event8", keys=[padd.BTN_SOUTH], axes=xpad())
    dev.name = "Wolf X-Box One (virtual) pad"
    opened = []

    def open_device(path):
        opened.append(path)
        return dev

    router = FakeRouter()
    pads = padd.Pads(router, open_device=open_device, sysfs=str(tmp_path),
                     list_nodes=lambda: ["/dev/input/event8"], start_reader=lambda *a: None)
    pads.scan()
    pads.scan()
    assert opened == ["/dev/input/event8"]
    assert router.added == [] and dev.closed and not dev.grabbed


class FakeRouter:
    def __init__(self):
        self.added, self.removed, self.updates = [], [], []

    def real_added(self, path):
        self.added.append(path)
        return len(self.added)

    def real_removed(self, path):
        self.removed.append(path)

    def update(self, path, state):
        self.updates.append((path, state))


class GrabDevice(FakeDevice):
    def __init__(self, path, events=(), **kw):
        super().__init__(**kw)
        self.path = path
        self.events = list(events)
        self.grabbed = self.closed = False

    def grab(self):
        self.grabbed = True

    def close(self):
        self.closed = True

    def read_loop(self):
        yield from self.events
        raise OSError(19, "No such device")


Event = namedtuple("Event", "type code value")


def test_host_pad_is_ignored_without_a_tv(tmp_path, monkeypatch):
    # ADR 0032: with no TV there is no TV front a host pad could play on, so it
    # is left to the host and said once per node, not grabbed.
    said = []
    monkeypatch.setattr(padd, "log", said.append)
    make_sysfs(tmp_path, "event1", "devices/pci0/usb/input/input1")
    dev = GrabDevice("/dev/input/event1", keys=[padd.BTN_SOUTH], axes=xpad())
    dev.name = "Xbox Wireless Controller"
    router = FakeRouter()
    pads = padd.Pads(router, open_device=lambda p: dev, sysfs=str(tmp_path),
                     list_nodes=lambda: ["/dev/input/event1"], start_reader=lambda *a: None, tv=False)
    pads.scan()
    pads.scan()
    assert router.added == []
    assert dev.closed and not dev.grabbed
    assert [m for m in said if "ignored" in m] == ["no TV: host pad Xbox Wireless Controller ignored"]


def test_tv_setting_defaults_to_on():
    # A missing key means on, so an install made before the setting keeps its TV.
    assert padd.tv_on({"TV": "off"}) is False
    assert padd.tv_on({"TV": "on"}) is True
    assert padd.tv_on({}) is True and padd.tv_on({"TV": ""}) is True


def test_scan_grabs_pads_and_skips_the_rest(tmp_path):
    for name, where in [("event1", "devices/pci0/usb/input/input1"), ("event2", "devices/pci0/kbd/input/input2"),
                        ("event3", "devices/virtual/input/input3")]:
        make_sysfs(tmp_path, name, where)
    devs = {"/dev/input/event1": GrabDevice("/dev/input/event1", keys=[padd.BTN_SOUTH], axes=xpad()),
            "/dev/input/event2": GrabDevice("/dev/input/event2", keys=[30, 31])}
    opened = []

    def open_device(path):
        opened.append(path)
        return devs[path]

    router = FakeRouter()
    pads = padd.Pads(router, open_device=open_device, sysfs=str(tmp_path),
                     list_nodes=lambda: sorted([*devs, "/dev/input/event3"]), start_reader=lambda *a: None)
    pads.scan()
    pads.scan()  # nothing opened twice
    assert opened == ["/dev/input/event1", "/dev/input/event2"]  # event3 is virtual, never opened
    assert router.added == ["/dev/input/event1"]
    assert devs["/dev/input/event1"].grabbed and not devs["/dev/input/event1"].closed
    assert devs["/dev/input/event2"].closed and not devs["/dev/input/event2"].grabbed


def test_reader_sends_state_on_syn_and_releases_on_unplug(tmp_path):
    dev = GrabDevice("/dev/input/event1", keys=[padd.BTN_SOUTH], pressed=[padd.BTN_SOUTH], axes=xpad(),
                     events=[Event(padd.EV_KEY, padd.BTN_SOUTH, 1), Event(padd.EV_SYN, padd.SYN_REPORT, 0)])
    make_sysfs(tmp_path, "event1", "devices/pci0/usb/input/input1")
    router = FakeRouter()
    pads = padd.Pads(router, open_device=lambda p: dev, sysfs=str(tmp_path),
                     list_nodes=lambda: ["/dev/input/event1"], start_reader=lambda *a: None)
    pads.scan()
    pads.read("/dev/input/event1")  # runs until the device goes away
    assert router.updates == [("/dev/input/event1", PadState(buttons=A))]
    assert router.removed == ["/dev/input/event1"] and dev.closed
    # The path is free again: a pad plugged in later on the same node is taken.
    pads.scan()
    assert router.added == ["/dev/input/event1", "/dev/input/event1"]


def test_reader_survives_router_errors(tmp_path):
    dev = GrabDevice("/dev/input/event1", keys=[padd.BTN_SOUTH], axes=xpad(),
                     events=[Event(padd.EV_SYN, padd.SYN_REPORT, 0)] * 2)
    make_sysfs(tmp_path, "event1", "devices/pci0/usb/input/input1")

    class Failing(FakeRouter):
        def update(self, path, state):
            super().update(path, state)
            raise DockerError(409, "container is not running")

    router = Failing()
    pads = padd.Pads(router, open_device=lambda p: dev, sysfs=str(tmp_path),
                     list_nodes=lambda: ["/dev/input/event1"], start_reader=lambda *a: None)
    pads.scan()
    pads.read("/dev/input/event1")
    assert len(router.updates) == 2 and router.removed == ["/dev/input/event1"]


def test_reader_logs_raw_guide_keys_and_dropped_events(tmp_path, monkeypatch):
    # A tap pressed and let go inside one report never shows in the state the
    # router sees; the raw lines show the pad did send it.
    said = []
    monkeypatch.setattr(padd, "log", said.append)
    dev = GrabDevice("/dev/input/event1", keys=[padd.BTN_SOUTH, padd.BTN_MODE], axes=xpad(),
                     events=[Event(padd.EV_KEY, padd.BTN_MODE, 1), Event(padd.EV_KEY, padd.BTN_MODE, 2),
                             Event(padd.EV_KEY, padd.BTN_MODE, 0), Event(padd.EV_SYN, padd.SYN_DROPPED, 0),
                             Event(padd.EV_SYN, padd.SYN_REPORT, 0)])
    make_sysfs(tmp_path, "event1", "devices/pci0/usb/input/input1")
    router = FakeRouter()
    pads = padd.Pads(router, open_device=lambda p: dev, sysfs=str(tmp_path),
                     list_nodes=lambda: ["/dev/input/event1"], start_reader=lambda *a: None)
    pads.scan()
    pads.read("/dev/input/event1")
    assert [m for m in said if "guide key" in m or "dropped" in m] == [
        "pad player 1: guide key down", "pad player 1: guide key up",
        "pad player 1: the kernel dropped events (SYN_DROPPED)"]
    assert router.updates == [("/dev/input/event1", PadState())]


# -- rumble --

def test_rumble_goes_to_the_players_real_pad(tmp_path, monkeypatch):
    monkeypatch.setattr(padd, "_rumble_effect", lambda effect_id, strong, weak: ("effect", effect_id, strong, weak))
    dev = GrabDevice("/dev/input/event1", keys=[padd.BTN_SOUTH], axes=xpad(), ff=[padd.FF_RUMBLE])
    make_sysfs(tmp_path, "event1", "devices/pci0/usb/input/input1")
    pads = padd.Pads(FakeRouter(), open_device=lambda p: dev, sysfs=str(tmp_path),
                     list_nodes=lambda: ["/dev/input/event1"], start_reader=lambda *a: None)
    pads.scan()
    pads.rumble(1, 40000, 1000)
    pads.rumble(1, 30000, 0)  # same effect id, updated in place
    pads.rumble(1, 0, 0)
    pads.rumble(2, 50000, 50000)  # no such player: ignored
    assert dev.uploads == [("effect", -1, 40000, 1000), ("effect", 7, 30000, 0)]
    assert dev.writes == [(padd.EV_FF, 7, 1), (padd.EV_FF, 7, 1), (padd.EV_FF, 7, 0)]


def test_rumble_ignored_without_force_feedback(tmp_path):
    dev = GrabDevice("/dev/input/event1", keys=[padd.BTN_SOUTH], axes=xpad())
    make_sysfs(tmp_path, "event1", "devices/pci0/usb/input/input1")
    pads = padd.Pads(FakeRouter(), open_device=lambda p: dev, sysfs=str(tmp_path),
                     list_nodes=lambda: ["/dev/input/event1"], start_reader=lambda *a: None)
    pads.scan()
    pads.rumble(1, 40000, 1000)
    assert dev.uploads == [] and dev.writes == []


# -- the virtual pad --

class FakeJoypad:
    def __init__(self):
        self.calls = []
        self.nodes = ["/dev/input/event40", "/dev/input/js3"]

    def set_pressed_buttons(self, b):
        self.calls.append(("buttons", b))

    def set_triggers(self, lt, rt):
        self.calls.append(("triggers", lt, rt))

    def set_stick(self, which, x, y):
        self.calls.append(("stick", which, x, y))

    def set_on_rumble(self, cb):
        self.calls.append(("rumble", cb))


def test_virtual_pad_sends_only_what_changed():
    joy = FakeJoypad()
    pad = padd.InputtinoPad(joy, rumble=print, sticks=("LS", "RS"))
    joy.calls.clear()
    pad.set(PadState(buttons=A, ls=(100, -100)))
    pad.set(PadState(buttons=A, ls=(100, -100), rt=9))
    pad.set(PadState())
    assert joy.calls == [("buttons", A), ("stick", "LS", 100, -100), ("triggers", 0, 9),
                         ("buttons", 0), ("triggers", 0, 0), ("stick", "LS", 0, 0)]
    assert pad.nodes() == ["/dev/input/event40", "/dev/input/js3"]
    pad.close()
    pad.set(PadState(buttons=B))  # after close: nothing, no crash
    assert joy.calls[-1][0] == "rumble"


# -- hot-plug into the app container --

class FakeDocker:
    def __init__(self, code=0, error=None, fail_on=None):
        self.code, self.error, self.fail_on = code, error, fail_on
        self.calls = []

    def exec(self, name, cmd, user="root", timeout=None):
        self.calls.append((name, cmd[-1], timeout))
        if self.error:
            raise self.error
        if self.fail_on and self.fail_on in cmd[-1]:
            return 1, "mknod: File exists"
        return self.code, "out"


class NodePad:
    def nodes(self):
        return ["/dev/input/event40", "/dev/input/js3"]


Stat = namedtuple("Stat", "st_rdev")


def fake_stat(path):
    return Stat({"/dev/input/event40": os.makedev(13, 104), "/dev/input/js3": os.makedev(13, 3)}[path])


def injector(tmp_path, docker):
    for name in ("event40", "js3"):
        d = tmp_path / "devices/virtual/input/input99" / name
        d.mkdir(parents=True)
        (tmp_path / "class/input").mkdir(parents=True, exist_ok=True)
        os.symlink(d, tmp_path / "class/input" / name)
    return padd.Injector(docker, stat=fake_stat, sysfs=str(tmp_path))


def test_inject_writes_hwdb_then_plugs_each_node(tmp_path):
    docker = FakeDocker()
    injector(tmp_path, docker).inject("couchdogs-tv-es-de", NodePad())
    cmds = [c for _, c, _ in docker.calls]
    # A node name left in the container (padd restarted, a failed plug)
    # would make mknod fail on every retry: cleared first.
    # It also gets a "remove" first: gilrs ignores an "add" on a name whose
    # dead pad it never saw go.
    assert cmds[0].startswith("if [ -e /dev/input/event40 ]; then /opt/couchdogs-tools/fake-udev -m ")
    assert cmds[0].endswith("; fi; rm -f /dev/input/event40 /run/udev/data/c13:104")
    assert "ACTION=remove\0" in base64.b64decode(cmds[0].split(" -m ")[1].split(";")[0]).decode()
    assert cmds[1].startswith("if [ -e /dev/input/js3 ]; then ")
    assert cmds[1].endswith("; fi; rm -f /dev/input/js3 /run/udev/data/c13:3")
    # Both nodes get udev data: Chromium (Electron apps) connects a pad only
    # through its js node, and only if libudev gives it ID_INPUT_JOYSTICK.
    assert cmds[2].startswith("mkdir -p /run/udev/data && printf") and cmds[2].endswith("/run/udev/data/c13:104")
    assert cmds[3].startswith("mkdir -p /run/udev/data && printf") and cmds[3].endswith("/run/udev/data/c13:3")
    assert cmds[4].startswith("mkdir -p /dev/input && mknod /dev/input/event40 c 13 104 && chmod 777")
    assert cmds[5].startswith("mkdir -p /dev/input && mknod /dev/input/js3 c 13 3 && chmod 777")
    assert len(cmds) == 6
    msg = base64.b64decode(cmds[4].rsplit(" ", 1)[1]).decode()
    assert "DEVPATH=/devices/virtual/input/input99/event40\0" in msg
    assert all(name == "couchdogs-tv-es-de" and timeout == padd.EXEC_TIMEOUT for name, _, timeout in docker.calls)


def test_inject_fails_on_nonzero_exit(tmp_path):
    with pytest.raises(padd.PaddError, match="exit 1"):
        injector(tmp_path, FakeDocker(code=1)).inject("couchdogs-tv-es-de", NodePad())


def test_inject_fails_when_the_exit_code_is_unknown(tmp_path):
    # Docker.exec gives -1 for an exec with no ExitCode (still running, or
    # lost by the daemon): padd must not take the pad as plugged in.
    with pytest.raises(padd.PaddError, match="exit -1"):
        injector(tmp_path, FakeDocker(code=-1)).inject("couchdogs-tv-es-de", NodePad())


def test_inject_unplugs_what_it_plugged_when_a_later_step_fails(tmp_path):
    docker = FakeDocker(fail_on="mknod /dev/input/js3")
    with pytest.raises(padd.PaddError, match="exit 1"):
        injector(tmp_path, docker).inject("couchdogs-tv-es-de", NodePad())
    cmds = [c for _, c, _ in docker.calls]
    assert cmds[5].startswith("mkdir -p /dev/input && mknod /dev/input/js3")
    rollback = cmds[6:]
    assert len(rollback) == 3
    assert rollback[0].startswith(FAKE_UDEV + " -m ") and rollback[0].endswith("&& rm /dev/input/event40")
    assert "ACTION=remove" in base64.b64decode(rollback[0].split(" -m ")[1].split(" ")[0]).decode()
    assert rollback[1:] == ["rm -f /run/udev/data/c13:104", "rm -f /run/udev/data/c13:3"]


def test_remove_unplugs_and_ignores_a_gone_container(tmp_path):
    docker = FakeDocker()
    inj = injector(tmp_path, docker)
    inj.remove("couchdogs-tv-es-de", NodePad())
    cmds = [c for _, c, _ in docker.calls]
    assert cmds[0].endswith("&& rm /dev/input/event40") and cmds[1] == "rm -f /run/udev/data/c13:104"
    assert cmds[2].endswith("&& rm /dev/input/js3") and cmds[3] == "rm -f /run/udev/data/c13:3"
    for status in (404, 409):
        padd.Injector(FakeDocker(error=DockerError(status, "gone")), stat=fake_stat,
                      sysfs=str(tmp_path)).remove("x", NodePad())  # no raise
    with pytest.raises(DockerError):
        padd.Injector(FakeDocker(error=DockerError(500, "boom")), stat=fake_stat,
                      sysfs=str(tmp_path)).remove("x", NodePad())


def test_failed_container_is_not_retried_at_event_rate():
    clock = [100.0]
    backoff = padd.Backoff(clock=lambda: clock[0])
    backoff.failed("c1")
    with pytest.raises(padd.PaddError):
        backoff.check("c1")
    backoff.check("c2")  # others unaffected
    clock[0] += padd.RETRY_AFTER
    backoff.check("c1")  # retried once the wait is over
    backoff.check("c1")


# -- runner side --

def test_go_home_never_raises():
    padd.go_home("tv", url="http://127.0.0.1:9")  # nothing listens: logged, no raise


class RecRouter:
    def __init__(self, error=None, input_screen="tv"):
        self.calls = []
        self.error = error
        self.screen = input_screen

    def input_screen(self, home):
        return self.screen

    def set_front(self, screen, container, gesture, pads="all"):
        self.calls.append(("front", screen, container, gesture) + ((pads,) if pads != "all" else ()))

    def forget(self, container):
        self.calls.append(("forget", container))
        if self.error:
            raise self.error

    def set_joins(self, joins):
        self.calls.append(("joins", joins))


@pytest.fixture
def server():
    started = []

    def start(router, inspect=None):
        srv = padd.make_api(router, "127.0.0.1", 0, inspect=inspect)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        started.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    yield start
    for srv in started:
        srv.shutdown()
        srv.server_close()


def post(url, body: bytes, headers=None):
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_padd_voice_names_the_tv_input_screen(server):
    # The voice service asks padd where the remote's keys go (Task 7).
    router = RecRouter(input_screen="d0123456789ab")
    url = server(router)
    assert get(url + "/voice") == (200, {"screen": "d0123456789ab"})


def test_api_front_and_forget(server):
    router = RecRouter()
    url = server(router)
    assert post(url + "/front", json.dumps({"screen": "tv", "container": "c1", "gesture": "long"}).encode())[0] == 200
    assert post(url + "/forget", json.dumps({"container": "c1"}).encode())[0] == 200
    assert router.calls == [("front", "tv", "c1", "long"), ("forget", "c1")]


def front(url, container="c1"):
    body = {"screen": "tv", "container": container, "gesture": "short"}
    return post(url + "/front", json.dumps(body).encode())[0]


def test_api_front_forgets_a_recreated_or_restarted_container(server, capsys):
    # Pads are tracked by name. A container recreated (or restarted) under
    # the same name has a fresh /dev: the old pads must be forgotten so they
    # are plugged in again.
    info = {}
    router = RecRouter()

    def inspect(name):
        if isinstance(info.get(name), Exception):
            raise info[name]
        return info.get(name)

    url = server(router, inspect=inspect)
    t1, t2 = "2026-11-14T10:00:00Z", "2026-11-14T10:05:00Z"
    info["c1"] = {"Id": "aaa", "State": {"StartedAt": t1}}
    assert front(url) == 200
    assert front(url) == 200  # same container: nothing forgotten
    info["c1"] = {"Id": "bbb", "State": {"StartedAt": t1}}  # recreated
    assert front(url) == 200
    info["c1"] = {"Id": "bbb", "State": {"StartedAt": t2}}  # restarted
    assert front(url) == 200
    info["c1"] = DockerError(0, "daemon not reachable")  # unknown: route, keep what we know
    assert front(url) == 200
    info["c1"] = {"Id": "bbb", "State": {"StartedAt": t2}}
    assert front(url) == 200
    assert router.calls == [("front", "tv", "c1", "short"), ("front", "tv", "c1", "short"),
                            ("forget", "c1"), ("front", "tv", "c1", "short"),
                            ("forget", "c1"), ("front", "tv", "c1", "short"),
                            ("front", "tv", "c1", "short"), ("front", "tv", "c1", "short")]
    assert "daemon not reachable" in capsys.readouterr().err


def test_api_forget_drops_the_known_container(server):
    info = {"c1": {"Id": "aaa", "State": {"StartedAt": "t1"}}}
    router = RecRouter()
    url = server(router, inspect=info.get)
    assert front(url) == 200
    assert post(url + "/forget", json.dumps({"container": "c1"}).encode())[0] == 200
    info["c1"] = {"Id": "bbb", "State": {"StartedAt": "t2"}}
    assert front(url) == 200  # already forgotten: not again
    assert [c[0] for c in router.calls] == ["front", "forget", "front"]


def test_api_front_forget_error_still_routes(server, capsys):
    info = {"c1": {"Id": "aaa", "State": {"StartedAt": "t1"}}}
    router = RecRouter(error=DockerError(500, "boom"))
    url = server(router, inspect=info.get)
    assert front(url) == 200
    info["c1"] = {"Id": "bbb", "State": {"StartedAt": "t1"}}
    assert front(url) == 200
    assert [c[0] for c in router.calls] == ["front", "forget", "front"]
    assert "boom" in capsys.readouterr().err


def test_api_client_gone_before_reply_is_quiet(server, capsys):
    url = server(RecRouter())
    port = int(url.rsplit(":", 1)[1])
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(b"POST /nope HTTP/1.1\r\nHost: x\r\nContent-Length: 100000\r\n\r\n" + b"x" * 10)
    s.close()
    time.sleep(0.2)
    assert "Traceback" not in capsys.readouterr().err


def test_api_forget_error_is_logged_not_fatal(server, capsys):
    url = server(RecRouter(error=DockerError(500, "boom")))
    status, body = post(url + "/forget", json.dumps({"container": "c1"}).encode())
    assert status == 200
    assert "boom" in capsys.readouterr().err


@pytest.mark.parametrize("path,body", [
    ("/front", b"not json"),
    ("/front", b"[1]"),
    ("/front", json.dumps({"screen": "tv", "container": "c1", "gesture": "sideways"}).encode()),
    ("/front", json.dumps({"screen": "tv", "container": "", "gesture": "short"}).encode()),
    ("/front", json.dumps({"screen": "tv", "container": 3, "gesture": "short"}).encode()),
    ("/forget", json.dumps({}).encode()),
    ("/joins", json.dumps({}).encode()),
    ("/joins", json.dumps({"joins": ["dabc"]}).encode()),
    ("/joins", json.dumps({"joins": {"dabc": 3}}).encode()),
])
def test_api_bad_requests(server, path, body):
    router = RecRouter()
    url = server(router)
    assert post(url + path, body)[0] == 400
    assert router.calls == []


def test_api_negative_content_length(server):
    router = RecRouter()
    url = server(router)
    port = int(url.rsplit(":", 1)[1])
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.putrequest("POST", "/front")
    conn.putheader("Content-Length", "-1")
    conn.endheaders()
    assert conn.getresponse().status == 400
    conn.close()


def test_api_joins(server):
    # M6c: the runner's whole join map, passed to the router as is.
    router = RecRouter()
    url = server(router)
    status, body = post(url + "/joins", json.dumps({"joins": {"d000000000001": "tv"}}).encode())
    assert status == 200 and body == {"joins": {"d000000000001": "tv"}}
    assert post(url + "/joins", json.dumps({"joins": {}}).encode())[0] == 200
    assert router.calls == [("joins", {"d000000000001": "tv"}), ("joins", {})]


def test_api_unknown_path(server):
    url = server(RecRouter())
    assert post(url + "/nope", b"{}")[0] == 404


def test_install_fake_udev(tmp_path):
    src = tmp_path / "fake-udev"
    src.write_bytes(b"\x7fELF")
    dest = tmp_path / "tools"
    dest.mkdir()
    padd.install_fake_udev(str(src), str(dest))
    out = dest / "fake-udev"
    assert out.read_bytes() == b"\x7fELF" and os.stat(out).st_mode & 0o777 == 0o755
    assert sorted(p.name for p in dest.iterdir()) == ["fake-udev"]


def test_go_home_names_the_screen():
    # The TV's Home is the bare path; a remote device's screen is its own
    # (the runner's /screens API), so its Guide must name it.
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    got = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(self.path)
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        padd.go_home("tv", url=url)
        padd.go_home("d0123456789ab", url=url)
        assert got == ["/home", "/screens/d0123456789ab/home"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_prompt_is_gone(server):
    # ADR 0027: no prompt on screen, so padd never mutes A and B.
    url = server(RecRouter())
    assert post(url + "/prompt", json.dumps({"screen": "tv", "id": 5}).encode())[0] == 404


def test_announce_sends_add_again_for_nodes_still_there(tmp_path):
    # The kiosk's gilrs enumerates pads, then starts its hotplug monitor on
    # another thread: a pad plugged in between is never seen. A second "add"
    # closes that gap; gilrs ignores an add for a node it already holds.
    docker = FakeDocker()
    injector(tmp_path, docker).announce("couchdogs-tv-shell", NodePad())
    cmds = [c for _, c, _ in docker.calls]
    assert len(cmds) == 2
    assert cmds[0].startswith("if [ -e /dev/input/event40 ]; then " + FAKE_UDEV + " -m ")
    assert cmds[0].endswith("; fi")
    msg = base64.b64decode(cmds[0].split(" -m ")[1].split(";")[0]).decode()
    assert "ACTION=add\0" in msg and "DEVNAME=/dev/input/event40\0" in msg
    assert "mknod" not in cmds[0] and "rm " not in cmds[0]
    assert cmds[1].startswith("if [ -e /dev/input/js3 ]; then ")


def test_only_shells_get_the_second_add():
    assert padd.needs_second_add("couchdogs-tv-shell")
    assert padd.needs_second_add("couchdogs-d9c68b515d77b-shell")
    # Apps are plugged once they are in front: their pad library is listening.
    assert not padd.needs_second_add("couchdogs-tv-es-de")
    assert not padd.needs_second_add("couchdogs-d9c68b515d77b-vacuumtube")


def test_api_front_passes_the_pads_mode(server):
    router = RecRouter()
    url = server(router)
    body = {"screen": "tv", "container": "c1", "gesture": "short", "pads": "one"}
    assert post(url + "/front", json.dumps(body).encode())[0] == 200
    body["pads"] = "two"
    assert post(url + "/front", json.dumps(body).encode())[0] == 400
    assert router.calls == [("front", "tv", "c1", "short", "one")]
