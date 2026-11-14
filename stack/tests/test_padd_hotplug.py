import base64
import os
import subprocess
from pathlib import Path

import pytest

import hotplug
from hotplug import (FAKE_UDEV, hwdb_entry, hwdb_name, hwdb_remove_cmd, hwdb_write_cmd,
                     plug_cmd, udev_events, unplug_cmd)

EVENT = {"ACTION": "add", "DEVNAME": "/dev/input/event21", "MAJOR": "13", "MINOR": "85"}
# What Wolf's map_to_string gives for EVENT: std::map order, '=' and '\0'.
WOLF_MSG = b"ACTION=add\0DEVNAME=/dev/input/event21\0MAJOR=13\0MINOR=85\0"


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def test_plug_cmd_is_wolfs_shell_form():
    assert FAKE_UDEV == "/opt/couchdogs-tools/fake-udev"
    assert plug_cmd(EVENT) == (
        "mkdir -p /dev/input && mknod /dev/input/event21 c 13 85 && chmod 777 /dev/input/event21"
        f" && /opt/couchdogs-tools/fake-udev -m {b64(WOLF_MSG)}")


def test_unplug_cmd_is_wolfs_shell_form():
    removed = dict(EVENT, ACTION="remove")
    msg = WOLF_MSG.replace(b"ACTION=add", b"ACTION=remove")
    assert unplug_cmd(removed) == f"/opt/couchdogs-tools/fake-udev -m {b64(msg)} && rm /dev/input/event21"


def test_without_devname_only_fake_udev_runs():
    assert plug_cmd({"ACTION": "add"}) == f"/opt/couchdogs-tools/fake-udev -m {b64(b'ACTION=add' + bytes(1))}"
    assert unplug_cmd({"ACTION": "remove"}) == \
        f"/opt/couchdogs-tools/fake-udev -m {b64(b'ACTION=remove' + bytes(1))}"


def test_message_keys_are_in_std_map_order():
    # '.INPUT_CLASS' sorts first ('.' < 'A'), as in Wolf's std::map.
    event = udev_events("/dev/input/event21", 13, 85, "/devices/virtual/input/input40/event21",
                        "add", now=lambda: 1700000000)[0]
    msg = base64.b64decode(plug_cmd(event).rsplit(" ", 1)[1])
    rows = msg.split(b"\0")
    assert rows[-1] == b""
    keys = [r.split(b"=", 1)[0].decode() for r in rows[:-1]]
    assert keys == sorted(keys) and keys[0] == ".INPUT_CLASS"


def test_udev_event_matches_wolfs_joypad_event():
    events = udev_events("/dev/input/event21", 13, 85, "/devices/virtual/input/input40/event21",
                         "add", now=lambda: 1700000000)
    assert events == [{
        "ACTION": "add",
        "SEQNUM": "7",
        "USEC_INITIALIZED": "1700000000",
        "SUBSYSTEM": "input",
        "ID_INPUT": "1",
        "ID_SERIAL": "noserial",
        "TAGS": ":seat:uaccess:",
        "CURRENT_TAGS": ":seat:uaccess:",
        "DEVNAME": "/dev/input/event21",
        "DEVPATH": "/devices/virtual/input/input40/event21",
        "MAJOR": "13",
        "MINOR": "85",
        "ID_INPUT_JOYSTICK": "1",
        ".INPUT_CLASS": "joystick",
    }]


def test_udev_event_remove_action():
    (event,) = udev_events("/dev/input/js3", 13, 3, "/devices/virtual/input/input40/js3", "remove")
    assert event["ACTION"] == "remove" and event["SUBSYSTEM"] == "input"
    assert event["ID_INPUT_JOYSTICK"] == "1"


def test_hwdb_entry_is_wolfs_joypad_entry():
    assert hwdb_entry() == "\n".join([
        "E:ID_INPUT=1", "E:ID_INPUT_JOYSTICK=1", "E:ID_BUS=usb",
        "G:seat", "G:uaccess", "Q:seat", "Q:uaccess", "V:1"])
    assert hwdb_name(13, 85) == "c13:85"


def test_hwdb_commands_write_and_remove_under_run_udev():
    write = hwdb_write_cmd(13, 85)
    assert write == f"mkdir -p /run/udev/data && printf '%s' '{hwdb_entry()}' > /run/udev/data/c13:85"
    assert hwdb_remove_cmd(13, 85) == "rm -f /run/udev/data/c13:85"


@pytest.mark.parametrize("bad", ["/dev/input/event1; reboot", "/dev/input/$(id)", "x y"])
def test_refuses_devname_that_is_not_a_plain_path(bad):
    with pytest.raises(ValueError):
        plug_cmd(dict(EVENT, DEVNAME=bad))
    with pytest.raises(ValueError):
        unplug_cmd(dict(EVENT, DEVNAME=bad))


UDEV_HOOK = Path(__file__).resolve().parent.parent / "overlays" / "cont-init" / "40-couchdogs-udev.sh"


def test_udev_hook_prepares_run_udev_when_sourced(tmp_path):
    udev = tmp_path / "udev"
    out = subprocess.run(["bash", "-c", f"source '{UDEV_HOOK}'; echo after ${{udev:-unset}}"],
                         env={"PATH": os.environ["PATH"], "COUCHDOGS_UDEV_DIR": str(udev)},
                         capture_output=True, text=True, check=True)
    assert out.stdout == "after unset\n"  # caller goes on, no variable leaks into it
    assert (udev / "data").is_dir() and (udev / "control").is_file()
    assert all(p.stat().st_mode & 0o777 == 0o777 for p in (udev, udev / "data", udev / "control"))


def test_udev_hook_failure_does_not_stop_the_caller(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    out = subprocess.run(["bash", "-c", f"set -e; source '{UDEV_HOOK}'; echo after"],
                         env={"PATH": os.environ["PATH"], "COUCHDOGS_UDEV_DIR": str(blocker / "udev")},
                         capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout == "after\n"
    assert "could not prepare" in out.stderr


def test_clear_cmd_removes_a_stale_node_and_its_hwdb_file():
    assert hotplug.clear_cmd("/dev/input/event40", (13, 104)) == "rm -f /dev/input/event40 /run/udev/data/c13:104"
    assert hotplug.clear_cmd("/dev/input/js3") == "rm -f /dev/input/js3"
    with pytest.raises(ValueError):
        hotplug.clear_cmd("/dev/input/x;reboot")


def test_clear_cmd_sends_remove_for_a_node_left_in_the_container():
    # An app that never heard "remove" for a dead pad on this name (gilrs)
    # ignores the "add" of the next pad that gets the same name.
    event = hotplug.udev_events("/dev/input/event40", 13, 104, "/devices/virtual/input/input99/event40",
                                "remove", now=lambda: 1.0)[0]
    cmd = hotplug.clear_cmd("/dev/input/event40", (13, 104), remove=event)
    assert cmd == (f"if [ -e /dev/input/event40 ]; then {hotplug.FAKE_UDEV} -m {hotplug._message(event)}; fi;"
                   " rm -f /dev/input/event40 /run/udev/data/c13:104")
