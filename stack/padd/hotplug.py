# Ported from Wolf (https://github.com/games-on-whales/wolf) at commit dfbcda0:
#   src/core/src/platforms/linux/uinput/uinput.hpp (gen_udev_base_event)
#   src/core/src/platforms/linux/uinput/joypad.cpp (XboxOneJoypad udev events, hwdb entry)
#   src/moonlight-server/runners/docker.cpp (the plug and unplug shell commands)
#   src/core/src/platforms/all/helpers/helpers/utils.hpp (map_to_string, base64)
#
# MIT License
#
# Copyright (c) 2021-2023 Games on Whales https://github.com/games-on-whales/
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
"""Hot-plugging a virtual pad into a running app container, the way Wolf does.

App containers have no udev daemon, so apps that watch for pads through
libudev (SDL, Dolphin) would never see one appear. Wolf's answer, kept here:
make the device node inside the container with mknod, write the hwdb file
libudev reads for its properties into /run/udev/data, and send the "add"
uevent on the container's netlink socket with Wolf's fake-udev tool. Unplug
is the "remove" uevent, then rm of the node.

Differences from Wolf: fake-udev is called by its path in the shared
`couchdogs-tools` volume, and the hwdb file is written by a command inside
the container (Wolf writes it on the host into a bind-mounted folder).
"""
import base64
import re
import time
from collections.abc import Callable

FAKE_UDEV = "/opt/couchdogs-tools/fake-udev"
HWDB_DIR = "/run/udev/data"

# Device paths go into a root shell inside the app container: only plain paths.
_SAFE_PATH = re.compile(r"/[A-Za-z0-9_./-]+")


def udev_events(node: str, major: int, minor: int, syspath: str, action: str = "add",
                now: Callable[[], float] = time.time) -> list[dict[str, str]]:
    """The uevent for one node of an Xbox pad (eventN or jsN).

    `syspath` is the node's sysfs path without the leading /sys, e.g.
    /devices/virtual/input/input40/event21. One event per node, as Wolf's
    XboxOneJoypad::get_udev_events builds one per get_nodes() entry.
    """
    event = {
        "ACTION": action,
        "SEQNUM": "7",  # Wolf: "We don't want to keep global state, let's hope it's not used"
        "USEC_INITIALIZED": str(int(now())),
        "SUBSYSTEM": "input",
        "ID_INPUT": "1",
        "ID_SERIAL": "noserial",
        "TAGS": ":seat:uaccess:",
        "CURRENT_TAGS": ":seat:uaccess:",
        "DEVNAME": node,
        "DEVPATH": syspath,
        "MAJOR": str(major),
        "MINOR": str(minor),
    }
    event["ID_INPUT_JOYSTICK"] = "1"
    event[".INPUT_CLASS"] = "joystick"
    return [event]


def hwdb_entry() -> str:
    """Wolf's hwdb file content for an Xbox pad (lines joined by newlines)."""
    return "\n".join(["E:ID_INPUT=1", "E:ID_INPUT_JOYSTICK=1", "E:ID_BUS=usb",
                      "G:seat", "G:uaccess", "Q:seat", "Q:uaccess", "V:1"])


def hwdb_name(major: int, minor: int) -> str:
    return f"c{major}:{minor}"


def hwdb_write_cmd(major: int, minor: int) -> str:
    # The content is our own constant (no quotes in it), so single quotes are safe.
    return (f"mkdir -p {HWDB_DIR} && printf '%s' '{hwdb_entry()}'"
            f" > {HWDB_DIR}/{hwdb_name(int(major), int(minor))}")


def hwdb_remove_cmd(major: int, minor: int) -> str:
    return f"rm -f {HWDB_DIR}/{hwdb_name(int(major), int(minor))}"


def _message(event: dict[str, str]) -> str:
    """Wolf's base64_encode(map_to_string(event)): `key=value\\0` rows in
    std::map order (byte order of the keys)."""
    raw = "".join(f"{key}={event[key]}\0" for key in sorted(event))
    return base64.b64encode(raw.encode()).decode()


def _devname(event: dict[str, str]) -> str:
    name = event["DEVNAME"]
    if not _SAFE_PATH.fullmatch(name):
        raise ValueError(f"refusing device path {name!r}")
    return name


def plug_cmd(event: dict[str, str]) -> str:
    if "DEVNAME" not in event:
        return f"{FAKE_UDEV} -m {_message(event)}"
    name = _devname(event)
    return (f"mkdir -p /dev/input && mknod {name} c {int(event['MAJOR'])} {int(event['MINOR'])}"
            f" && chmod 777 {name} && {FAKE_UDEV} -m {_message(event)}")


def announce_cmd(event: dict[str, str]) -> str:
    """The "add" uevent again for a node already made, only if it is still
    there (the pad may have gone meanwhile). No mknod: the node exists."""
    name = _devname(event)
    return f"if [ -e {name} ]; then {FAKE_UDEV} -m {_message(event)}; fi"


def unplug_cmd(event: dict[str, str]) -> str:
    if "DEVNAME" not in event:
        return f"{FAKE_UDEV} -m {_message(event)}"
    return f"{FAKE_UDEV} -m {_message(event)} && rm {_devname(event)}"


def clear_cmd(node: str, hwdb: tuple[int, int] | None = None,
              remove: dict[str, str] | None = None) -> str:
    """Removes a node name (and the hwdb file of the node about to be made)
    left in the container, so Wolf's mknod does not fail with "File exists".
    That happens when padd restarts while an app runs, or a plug failed part
    way, and a new pad gets the same node name.

    With `remove` (the "remove" uevent for this node), a node still there is
    announced as gone first: the app may still hold the dead pad that had
    the name, and gilrs (the shell) ignores an "add" for a name it believes
    connected until it hears "remove"."""
    name = _devname({"DEVNAME": node})
    rm = f"rm -f {name}" if hwdb is None else f"rm -f {name} {HWDB_DIR}/{hwdb_name(int(hwdb[0]), int(hwdb[1]))}"
    if remove is None:
        return rm
    if _devname(remove) != name:
        raise ValueError(f"remove event is for {remove['DEVNAME']!r}, not {name!r}")
    # Not chained with &&: the stale node goes even if the uevent fails.
    return f"if [ -e {name} ]; then {FAKE_UDEV} -m {_message(remove)}; fi; {rm}"
