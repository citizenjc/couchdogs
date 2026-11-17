"""The TV's viewer of a device screen (M6c step 2, ADR 0018).

A GStreamer pipeline in `couchdogs-viewer:local` (stack/images/viewer) that
runs on the TV's screen like an app: same labels, so window tagging, cleanup,
Home when it exits and the memory budget all treat it as one. The device's
PipeWire socket is mounted read-only; the viewer only reads its picture and
sound, on the same machine, so nothing is encoded.
"""
import time
from collections.abc import Mapping

from images import core_image

from spec import RUN_DIR, SCREENS_VOLUME, TV, screen_mounts, volume_mount

VIEWER_APP = "watch"  # a reserved recipe id (recipes.py)
VIEWER_MEM = 256 * 1024**2
WATCH_DIR = "/run/watch"
WATCH_LABEL = "couchdogs.watch"


def viewer_spec(device: str, appid: int, env: Mapping[str, str], title: str = "") -> tuple[str, dict]:
    """The create body of the viewer of `device` (an id screens.py checked).
    `title` is the device's name, drawn in a corner of the TV picture so the
    room can tell the TV shows another screen (view.sh)."""
    name = f"couchdogs-{TV}-{VIEWER_APP}"
    return name, {
        "Image": core_image("viewer", env),
        "Hostname": name,
        "Env": [
            f"WATCH_PIPEWIRE={WATCH_DIR}/pipewire-0",
            "DISPLAY=:0",
            f"XDG_RUNTIME_DIR={RUN_DIR}",
            f"PULSE_SERVER=unix:{RUN_DIR}/pulse/native",
            f"COUCHDOGS_APPID={appid}",
            f"WATCH_NAME={title}",
        ],
        "Labels": {
            "couchdogs.screen": TV,
            "couchdogs.app": VIEWER_APP,
            "couchdogs.appid": str(appid),
            "couchdogs.started": str(int(time.time())),
            WATCH_LABEL: device,
        },
        "HostConfig": {
            # Equal: no swap on top of the cap (shared host).
            "Memory": VIEWER_MEM,
            "MemorySwap": VIEWER_MEM,
            # The TV's X11 and sound, plus the device's PipeWire, read-only:
            # connecting to a socket needs no write access.
            "Mounts": screen_mounts(TV) + [
                volume_mount(SCREENS_VOLUME, WATCH_DIR, read_only=True, subpath=f"{device}/run"),
            ],
            "Devices": [],
            # ximagesink's MIT-SHM needs the screen's IPC namespace, as every app.
            "IpcMode": "host",
            # It talks only over the two mounted sockets.
            "NetworkMode": "none",
            "Init": True,
        },
    }
