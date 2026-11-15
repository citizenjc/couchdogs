"""padd reads pads with SDL's layout from SDL_GameControllerDB (ADR 0014).
Fakes only: no evdev, no kernel."""
from collections import namedtuple

import pytest

import padd
import sdlmap
from router import (A, B, BACK, DPAD_DOWN, DPAD_LEFT, DPAD_RIGHT, DPAD_UP, HOME, LEFT_BUTTON,
                    LEFT_STICK, RIGHT_BUTTON, RIGHT_STICK, START, X, Y, PadState)
from test_padd_evdev import Event, FakeDevice, FakeRouter, GrabDevice, make_sysfs

DeviceInfo = namedtuple("DeviceInfo", "bustype vendor product version")
KEY_MENU = 139
ABS_HAT1X = 0x12
HAT = (-1, 1)
FULL = (0, 65535)       # the Bluetooth Xbox pad's sticks
TRIGGER = (0, 1023)     # and its triggers

XBOX_BT_LINE = ("050000005e040000e002000003090000,Xbox One Controller,a:b0,b:b1,back:b6,dpdown:h0.4,"
                "dpleft:h0.8,dpright:h0.2,dpup:h0.1,guide:b10,leftshoulder:b4,leftstick:b8,lefttrigger:a2,"
                "leftx:a0,lefty:a1,rightshoulder:b5,rightstick:b9,righttrigger:a5,rightx:a3,righty:a4,"
                "start:b7,x:b2,y:b3,platform:Linux,")
DB_TEXT = "\n".join([
    "# Game Controller DB for SDL in 2.0.16 format",
    "",
    # Same pad on another platform: its numbering is not Linux evdev's.
    "050000005e040000e002000003090000,Xbox One Controller (mac),a:b9,b:b8,platform:Mac OS X,",
    XBOX_BT_LINE,
    # Made up: half axes, an inverted axis, a button as a trigger, buttons as a stick.
    "03000000341200007856000001000000,Made Up Pad,a:b0,b:b1,lefttrigger:b2,righttrigger:+a2,"
    "dpup:-a3,dpdown:+a3,leftx:a0,lefty:a1~,+rightx:b3,-rightx:b4,misc1:b5,paddle1:b40,x:b41,"
    "platform:Linux,",
    # A name CRC in bytes 2..3 (newer SDL writes them); version 0.
    "03001a2b4d4300004c41000000000000,CRC Pad,a:b1,b:b0,platform:Linux,",
    "not a mapping line",
])

XBOX_KEYS = list(range(0x130, 0x13A)) + [KEY_MENU]


def xbox_bt(pressed=(), **values):
    """The Bluetooth Xbox pad as the kernel shows it (hid-generic over uhid):
    keys 0x130..0x139 and KEY_MENU, axes X Y Z RX RY RZ HAT0X HAT0Y."""
    axes = {padd.ABS_X: (*FULL, 32768), padd.ABS_Y: (*FULL, 32768), padd.ABS_Z: (*TRIGGER, 0),
            padd.ABS_RX: (*FULL, 32768), padd.ABS_RY: (*FULL, 32768), padd.ABS_RZ: (*TRIGGER, 0),
            padd.ABS_HAT0X: (*HAT, 0), padd.ABS_HAT0Y: (*HAT, 0)}
    for code, value in values.items():
        lo, hi, _ = axes[getattr(padd, code)]
        axes[getattr(padd, code)] = (lo, hi, value)
    dev = FakeDevice(keys=XBOX_KEYS, axes=axes, pressed=pressed)
    dev.info = DeviceInfo(0x0005, 0x045E, 0x02E0, 0x0903)
    return dev


@pytest.fixture
def db():
    return sdlmap.parse(DB_TEXT)


def mapping_for(db, dev):
    return sdlmap.for_device(db, dev.info, dev.keys, list(dev.axes))


def test_guid_is_sdls_linux_guid():
    assert sdlmap.guid(0x0005, 0x045E, 0x02E0, 0x0903) == "050000005e040000e002000003090000"


def test_parse_keeps_linux_entries_only(db):
    assert db["050000005e040000e002000003090000"] == XBOX_BT_LINE
    assert all("platform:Linux" in line for line in db.values())
    assert len(db) == 3


def test_load_reads_a_file(tmp_path):
    path = tmp_path / "gamecontrollerdb.txt"
    path.write_text(DB_TEXT)
    assert sdlmap.load(str(path)) == sdlmap.parse(DB_TEXT)


def test_xbox_bluetooth_pad_at_rest(db):
    m = mapping_for(db, xbox_bt())
    assert m is not None and m.name == "Xbox One Controller"
    assert m.read(xbox_bt()) == PadState()


@pytest.mark.parametrize("code,bit", [
    (0x130, A), (0x131, B), (0x132, X), (0x133, Y), (0x134, LEFT_BUTTON), (0x135, RIGHT_BUTTON),
    (0x136, BACK), (0x137, START), (0x138, LEFT_STICK), (0x139, RIGHT_STICK), (KEY_MENU, HOME),
])
def test_xbox_bluetooth_pad_buttons(db, code, bit):
    dev = xbox_bt(pressed=[code])
    assert mapping_for(db, dev).read(dev).buttons == bit


def test_xbox_bluetooth_pad_axes_and_hat(db):
    dev = xbox_bt(ABS_Z=1023, ABS_RZ=512, ABS_X=65535, ABS_Y=0, ABS_RX=0, ABS_RY=65535,
                  ABS_HAT0X=1, ABS_HAT0Y=-1)
    # PadState y is up-positive: the stick pushed up (ABS_Y at its min) is +32767.
    assert mapping_for(db, dev).read(dev) == PadState(
        buttons=DPAD_UP | DPAD_RIGHT, lt=255, rt=128, ls=(32767, 32767), rs=(-32768, -32767))
    dev = xbox_bt(ABS_HAT0X=-1, ABS_HAT0Y=1)
    assert mapping_for(db, dev).read(dev).buttons == DPAD_DOWN | DPAD_LEFT


def test_padds_xpad_table_would_get_this_pad_wrong(db):
    # The bug this fixes: read_state took Start (0x137) for RB and Guide was lost.
    dev = xbox_bt(pressed=[0x137, KEY_MENU])
    assert padd.read_state(dev).buttons == RIGHT_BUTTON
    assert mapping_for(db, dev).read(dev).buttons == START | HOME


def test_other_version_falls_back_to_bus_vendor_product(db):
    dev = xbox_bt(pressed=[0x137])
    dev.info = DeviceInfo(0x0005, 0x045E, 0x02E0, 0x0905)
    m = mapping_for(db, dev)
    assert m is not None and m.name == "Xbox One Controller"
    assert m.read(dev).buttons == START


def test_db_entry_with_a_name_crc_matches(db):
    dev = FakeDevice(keys=[0x130, 0x131], pressed=[0x130], axes={})
    dev.info = DeviceInfo(0x0003, 0x434D, 0x414C, 0x0000)
    m = mapping_for(db, dev)
    assert m is not None and m.name == "CRC Pad"
    assert m.read(dev).buttons == B


def test_unknown_pad_has_no_mapping(db):
    dev = xbox_bt()
    dev.info = DeviceInfo(0x0003, 0x1111, 0x2222, 0x0100)
    assert mapping_for(db, dev) is None
    # A Bluetooth pad's GUID does not match the same ids on USB.
    dev.info = DeviceInfo(0x0003, 0x045E, 0x02E0, 0x0903)
    assert mapping_for(db, dev) is None


# -- the made-up pad: half axes, inversion, buttons as trigger and stick --

def made_up(pressed=(), a0=0, a1=0, a2=0, a3=0):
    stick = (-32768, 32767)
    dev = FakeDevice(keys=[0x130, 0x131, 0x132, 0x133, 0x134, 0x135], pressed=pressed,
                     axes={padd.ABS_X: (*stick, a0), padd.ABS_Y: (*stick, a1),
                           padd.ABS_Z: (*stick, a2), padd.ABS_RX: (*stick, a3)})
    dev.info = DeviceInfo(0x0003, 0x1234, 0x5678, 0x0001)
    return dev


def test_button_as_trigger(db):
    dev = made_up(pressed=[0x132])
    assert mapping_for(db, dev).read(dev).lt == 255


def test_half_axis_as_trigger_uses_centre_to_max(db):
    for value, rt in [(-32768, 0), (0, 0), (16384, 128), (32767, 255)]:
        dev = made_up(a2=value)
        assert mapping_for(db, dev).read(dev).rt == rt, value


def test_half_axes_as_buttons_past_half(db):
    m = mapping_for(db, made_up())
    assert m.read(made_up(a3=-20000)).buttons == DPAD_UP
    assert m.read(made_up(a3=-10000)).buttons == 0
    assert m.read(made_up(a3=20000)).buttons == DPAD_DOWN


def test_inverted_axis(db):
    m = mapping_for(db, made_up())
    # lefty:a1~ : the axis at its max is SDL's lefty at its min (up), so up-positive +32767.
    assert m.read(made_up(a1=32767)).ls == (0, 32767)
    assert m.read(made_up(a1=-32768)).ls == (0, -32767)


def test_buttons_as_half_stick_outputs(db):
    m = mapping_for(db, made_up())
    assert m.read(made_up(pressed=[0x133])).rs == (32767, 0)
    assert m.read(made_up(pressed=[0x134])).rs == (-32768, 0)


def test_unknown_targets_and_missing_inputs_are_ignored(db):
    # misc1:b5 is not an Xbox button; paddle1:b40 and x:b41 name buttons the pad does not have.
    dev = made_up(pressed=[0x135])
    assert mapping_for(db, dev).read(dev) == PadState()


def test_button_numbering_puts_joystick_buttons_first():
    # SDL numbers BTN_JOYSTICK (0x120) and up first, then the codes below it.
    m = sdlmap.compile_mapping("x,Order,a:b0,b:b1,x:b2,platform:Linux,", [KEY_MENU, 0x130, 0x120], [])
    dev = FakeDevice(keys=[KEY_MENU, 0x130, 0x120], pressed=[0x120, KEY_MENU], axes={})
    assert m.read(dev).buttons == A | X


def test_axis_numbering_skips_hats():
    m = sdlmap.compile_mapping("x,Order,leftx:a0,rightx:a1,dpleft:h1.8,platform:Linux,",
                               [], [padd.ABS_HAT0X, ABS_HAT1X, 0x18, padd.ABS_X])
    dev = FakeDevice(axes={padd.ABS_X: (-1, 1, 1), 0x18: (-1, 1, -1), padd.ABS_HAT0X: (*HAT, 0),
                           ABS_HAT1X: (*HAT, -1)})
    assert m.read(dev) == PadState(buttons=DPAD_LEFT, ls=(32767, 0), rs=(-32768, 0))


# -- padd uses it --

def take(tmp_path, dev, sdl_db):
    make_sysfs(tmp_path, "event1", "devices/virtual/misc/uhid/0005:045E:02E0.0001/input/input1")
    router = FakeRouter()
    pads = padd.Pads(router, open_device=lambda p: dev, sysfs=str(tmp_path),
                     list_nodes=lambda: ["/dev/input/event1"], start_reader=lambda *a: None, sdl_db=sdl_db)
    pads.scan()
    pads.read("/dev/input/event1")
    return router


def grab_xbox_bt(pressed):
    dev = GrabDevice("/dev/input/event1", keys=XBOX_KEYS, pressed=pressed, axes=xbox_bt().axes,
                     events=[Event(padd.EV_SYN, padd.SYN_REPORT, 0)])
    dev.info = DeviceInfo(0x0005, 0x045E, 0x02E0, 0x0903)
    return dev


def test_padd_reads_a_known_pad_with_its_sdl_mapping(tmp_path, db, capsys):
    router = take(tmp_path, grab_xbox_bt([0x137, KEY_MENU]), db)
    assert router.updates == [("/dev/input/event1", PadState(buttons=START | HOME))]
    assert 'uses SDL mapping "Xbox One Controller"' in capsys.readouterr().err


def test_padd_reads_an_unknown_pad_as_xpad(tmp_path, db, capsys):
    dev = grab_xbox_bt([0x137])
    dev.info = DeviceInfo(0x0003, 0x1111, 0x2222, 0x0100)
    router = take(tmp_path, dev, db)
    assert router.updates == [("/dev/input/event1", PadState(buttons=RIGHT_BUTTON))]
    assert "not in the controller database, xpad layout" in capsys.readouterr().err


def test_padd_without_a_db_reads_as_xpad(tmp_path):
    router = take(tmp_path, grab_xbox_bt([0x137]), {})
    assert router.updates == [("/dev/input/event1", PadState(buttons=RIGHT_BUTTON))]


def test_padd_device_without_info_reads_as_xpad(tmp_path, db):
    dev = grab_xbox_bt([0x137])
    del dev.info
    router = take(tmp_path, dev, db)
    assert router.updates == [("/dev/input/event1", PadState(buttons=RIGHT_BUTTON))]


def test_missing_db_file_logs_and_falls_back(tmp_path, capsys):
    assert padd.load_sdl_db(str(tmp_path / "nope.txt")) == {}
    assert "controller database" in capsys.readouterr().err
    bad = tmp_path / "bad.txt"
    bad.write_bytes(b"\xff\xfe\x00 not utf-8 \xff")
    assert padd.load_sdl_db(str(bad)) == {}


def test_db_file_loads(tmp_path):
    path = tmp_path / "gamecontrollerdb.txt"
    path.write_text(DB_TEXT)
    assert padd.load_sdl_db(str(path)) == sdlmap.parse(DB_TEXT)


def test_guide_keys_are_the_codes_mapped_to_guide(db):
    # padd logs these raw, to see a Guide tap the per-SYN state never showed.
    assert mapping_for(db, xbox_bt()).guide_keys() == {KEY_MENU}
