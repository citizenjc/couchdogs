"""The Docker create body for one recipe on one screen.

Apps run as X11 clients of the screen's own Gamescope (DISPLAY=:0 through
the screen's shared X11 socket volume) and play sound through the screen's
PipeWire. No RUN_SWAY / RUN_GAMESCOPE: the app does not start a compositor
of its own. Host paths come only from `env` (.env): recipes name household
folders, never paths.
"""
import os
import sys
import time
from pathlib import Path
from typing import Mapping

from recipes import Mount, Recipe, RecipeError, folder_path
from roms import list_folders, match_folders, parse_aliases

UID = GID = 1000
USER = "retro"
TV = "tv"
RUN_DIR = "/run/couchdogs"
# One volume for every device screen, one subpath per screen (screens.py).
SCREENS_VOLUME = "couchdogs-screens"
SOUND = "/dev/snd"


GPU_CAPABILITIES = ["gpu", "graphics", "display", "video", "compute", "utility"]


def gpu_requests(env: Mapping[str, str]) -> list[dict]:
    """Docker `DeviceRequests` asking the NVIDIA Container Toolkit for the GPU (ADR 0023).

    NVIDIA's user-space libraries must match the host's kernel module, so the
    toolkit injects them when a container asks; the /dev/dri nodes stay, since
    Gamescope still opens the DRM card. Empty for AMD, Intel and an unset
    GPU_VENDOR: callers then leave the key out, so those bodies do not change.
    """
    if (env.get("GPU_VENDOR") or "").strip().lower() != "nvidia":
        return []
    return [{"Driver": "nvidia", "Count": -1, "Capabilities": [list(GPU_CAPABILITIES)]}]


def _required(env: Mapping[str, str], key: str, why: str) -> str:
    value = env.get(key, "").rstrip("/")
    if not value:
        raise RecipeError(f"set {key} in .env ({why})")
    return value


def app_home(app_id: str, env: Mapping[str, str]) -> str:
    """Host path of an app's home (profile, saves, settings): DATA_DIR/apps/<id>."""
    return f"{_required(env, 'DATA_DIR', f'{app_id} keeps its settings there')}/apps/{app_id}"


def _device(path: str) -> dict:
    return {"PathOnHost": path, "PathInContainer": path, "CgroupPermissions": "rwm"}


def volume_mount(source: str, target: str, read_only: bool = False,
                 subpath: str | None = None) -> dict:
    """A named volume mount, or one subpath of it.

    VolumeOptions.Subpath needs Docker Engine 26+ (API 1.45): an older daemon
    would silently mount the whole volume, mixing every screen's sockets.
    """
    mount = {"Type": "volume", "Source": source, "Target": target, "ReadOnly": read_only}
    if subpath is not None:
        mount["VolumeOptions"] = {"Subpath": subpath}
    return mount


def screen_mounts(screen: str) -> list[dict]:
    """The X11 socket and runtime dir a screen and its clients share.

    The TV keeps its two volumes; a device screen gets its own subpath of the
    one shared volume, so stopping it never touches another screen's files.
    """
    if screen == TV:
        return [volume_mount(f"couchdogs-{TV}-x11", "/tmp/.X11-unix"),
                volume_mount(f"couchdogs-{TV}-run", RUN_DIR)]
    return [volume_mount(SCREENS_VOLUME, "/tmp/.X11-unix", subpath=f"{screen}/x11"),
            volume_mount(SCREENS_VOLUME, RUN_DIR, subpath=f"{screen}/run")]


def _system_binds(mount: Mount, path: str, env: Mapping[str, str]) -> list[str]:
    """One bind per subfolder, under its ES-DE system name.

    The runner sees the folder at <FOLDER>_LIST_DIR (default /<folder>, a
    read-only mount in the runner container) and binds the host path.
    """
    key = f"{mount.folder.upper()}_LIST_DIR"
    listing = Path(env.get(key) or f"/{mount.folder}")
    try:
        folders = list_folders(listing)
        aliases = parse_aliases(Path(env.get("ALIASES") or "/couchdogs/rom-aliases").read_text())
    except OSError as e:
        raise RecipeError(f"folder {mount.folder!r}: cannot list it ({e})") from None
    systems, log = match_folders(folders, aliases)
    for line in log:
        print(f"runner: {line}", file=sys.stderr)
    mode = "ro" if mount.read_only else "rw"
    target = mount.target.rstrip("/")
    binds = []
    for system, folder in sorted(systems.items()):
        if ":" in folder:  # Docker's bind syntax is colon-separated
            print(f"runner: {mount.folder}: {folder}: skipped, ':' in the name", file=sys.stderr)
            continue
        source = f"{path}/{folder}"
        link = listing / folder
        if link.is_symlink():
            # A link inside the library does not resolve in the app's container
            # (Docker follows it on the host only for a bind source it is
            # given directly), so bind what it points at. A relative target
            # is relative to the link's folder on the HOST, not to this
            # container's view of it.
            source = os.path.normpath(os.path.join(path, os.readlink(link)))
            if source == path or source.startswith(path + "/"):
                # Inside the library: the runner can see it, so a dangling
                # link is caught here (Docker would make an empty root-owned
                # folder for a missing bind source). Outside it, the runner
                # has no view of the host, so the target is trusted.
                if not (listing / os.path.relpath(source, path)).is_dir():
                    print(f"runner: {mount.folder}: {folder}: skipped, link target missing",
                          file=sys.stderr)
                    continue
            if ":" in source:
                print(f"runner: {mount.folder}: {folder}: skipped, ':' in the link target",
                      file=sys.stderr)
                continue
        binds.append(f"{source}:{target}/{system}:{mode}")
    return binds


def container_spec(recipe: Recipe, screen: str, appid: int,
                   env: Mapping[str, str]) -> tuple[str, dict]:
    """Container name and create body; RecipeError when .env lacks a value it needs."""
    name = f"couchdogs-{screen}-{recipe.id}"

    binds: list[str] = []
    for mount in recipe.mounts:
        try:
            path = folder_path(mount.folder, env)
        except RecipeError:
            if mount.optional:
                continue
            raise
        if mount.systems:
            binds += _system_binds(mount, path, env)
        else:
            binds.append(f"{path}:{mount.target}:{'ro' if mount.read_only else 'rw'}")

    binds.append(f"{app_home(recipe.id, env)}:/home/{USER}:rw")

    # The cont-init hooks (udev for padd's pads, the ES-DE overlay) are baked
    # into the app images; nothing is bound from the stack folder.

    devices = []
    requests = []
    for dev in recipe.devices:
        if dev == "gpu":
            requests = gpu_requests(env)
            devices.append(_device(_required(env, "RENDER_NODE", f"{recipe.id} needs the GPU")))
        elif dev == "sound":
            devices.append(_device(SOUND))

    system_env = {
        "DISPLAY": ":0",
        "XDG_RUNTIME_DIR": RUN_DIR,
        "PULSE_SERVER": f"unix:{RUN_DIR}/pulse/native",
        "PUID": str(UID),
        "PGID": str(GID),
        "UNAME": USER,
        "COUCHDOGS_APPID": str(appid),
    }
    body = {
        "Image": recipe.image,
        "Hostname": name,
        # The system values win: a recipe that set DISPLAY or the runtime dir
        # would cut its app off from the screen, its sound or its appid.
        "Env": [f"{k}={v}" for k, v in system_env.items()]
               + [f"{k}={v}" for k, v in recipe.env.items() if k not in system_env],
        "Labels": {
            "couchdogs.screen": screen,
            "couchdogs.app": recipe.id,
            "couchdogs.appid": str(appid),
            "couchdogs.started": str(int(time.time())),
        },
        "HostConfig": {
            # Equal: the app gets no swap on top of its cap (shared host).
            "Memory": recipe.mem_limit,
            "MemorySwap": recipe.mem_limit,
            "Binds": binds,
            "Mounts": screen_mounts(screen) + [
                volume_mount("couchdogs-tools", "/opt/couchdogs-tools", read_only=True),
            ],
            "Devices": devices,
            # Pads (char major 13) are created later by padd through fake-udev.
            "DeviceCgroupRules": ["c 13:* rmw"],
            # As Wolf runs apps: Xwayland's MIT-SHM needs the screen's IPC namespace.
            "IpcMode": "host",
            "Tmpfs": {"/run/udev": "mode=755"},
            "NetworkMode": "bridge",
            # padd's fake-udev sends the pad's "add" uevent on the app's
            # netlink socket: EPERM without NET_ADMIN (Wolf adds it to every
            # app too). It is scoped to the app's own bridge network namespace.
            "CapAdd": ["NET_ADMIN"] + [c for c in recipe.cap_add if c != "NET_ADMIN"],
            # Docker's tini as PID 1 passes the stop signal on. As PID 1
            # itself an app without a SIGTERM handler (Plex's bwrap) ignores
            # it, and every stop waited the whole grace period.
            "Init": True,
        },
    }
    if requests:
        body["HostConfig"]["DeviceRequests"] = requests
    opts = [o for o in recipe.security_opt if o != "systempaths=unconfined"]
    if opts:
        body["HostConfig"]["SecurityOpt"] = opts
    if "systempaths=unconfined" in recipe.security_opt:
        # A docker CLI option; the API takes it as empty path lists.
        body["HostConfig"]["MaskedPaths"] = []
        body["HostConfig"]["ReadonlyPaths"] = []
    if recipe.command:
        body["Cmd"] = list(recipe.command)
    return name, body
