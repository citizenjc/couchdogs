"""A screen of its own for every remote device (M6a).

The TV's screen is compose's `screen-tv`. For a Moonlight device the server
asks the runner for that device's screen (`POST /screens`); the runner starts
a headless Gamescope container of its own (`couchdogs-screen-<device>`) and a
shell container in front of it (`couchdogs-<device>-shell`). Both mount one
shared volume by Docker volume subpath (`<device>/x11` and `<device>/run`),
so a device screen's X11 and PipeWire sockets live beside the TV's and
stopping a screen never touches another screen's files.

State lives in Docker, like the TV's: a screen is the containers carrying
`couchdogs.screen=<device>`, so a restarted runner or server finds them again
instead of starting a second copy (Review Focus 4), and a stopped container is
started again rather than recreated.

A released screen keeps running until nobody has launched it for
SCREEN_IDLE_MINUTES (default 30): then its apps are stopped with the grace
they get on a normal stop, and then the shell and the screen are stopped and
kept (never removed, so no volume data can go with them). The next launch
starts them again.
"""
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Mapping

from dockerapi import Docker, DockerError
from focus import TIMEOUT, Screen
from render import ConfigError, parse_size
from runner import Runner, RunnerError, log
from spec import RUN_DIR, SCREENS_VOLUME, volume_mount

# d + the first 12 hex chars of sha256 of the client certificate's DER
# (global constraints). Never build a container name, path or URL from
# anything else: the server sends the device id in a request body.
DEVICE_RE = re.compile(r"^d[0-9a-f]{12}$")
SCREEN_IMAGE = "couchdogs-screen:local"
SHELL_IMAGE = "couchdogs-shell:local"
SHELL_HOOK = "overlays/cont-init/40-couchdogs-udev.sh"
ENTRY = "screen/entry.sh"
# Where the runner mounts the shared volume; the server sees the same paths
# under /run/couchdogs-screens (compose mounts it into both).
SCREENS_DIR = "/run/couchdogs-screens"
RUNNER_URL = "http://runner:8980"
SCREEN_MEM = 1024**3
DEFAULT_SHELL_MEM = "2g"
DEFAULT_IDLE_MINUTES = 30
READY_TIMEOUT = 30  # s: a cold screen starts PipeWire and Gamescope in a few
POLL = 0.2
NODE = ["pw-cli", "ls", "Node"]  # Gamescope's node.name is "gamescope" (session_manager.hpp)


class ScreenError(Exception):
    """A /screens request the caller got wrong: 400."""


class ScreenNotReady(Exception):
    """The screen runs but does not stream yet: 503, and it is left running
    so the next /screens reuses it instead of starting another."""


def _check(device: str):
    if not isinstance(device, str) or not DEVICE_RE.fullmatch(device):
        raise ScreenError(f"not a device id: {device!r} (expected d + 12 hex characters)")


def _name(entry: dict) -> str:
    return (entry.get("Names") or ["/"])[0].lstrip("/")


def _device(path: str) -> dict:
    return {"PathOnHost": path, "PathInContainer": path, "CgroupPermissions": "rwm"}


class Screens:
    def __init__(self, env: Mapping[str, str], docker: Docker, padd,
                 clock=time.time, sleep=time.sleep):
        self.env = env
        self.docker = docker
        self.padd = padd
        self.clock = clock
        self.sleep = sleep
        self.root = Path(env.get("SCREENS_DIR") or SCREENS_DIR)
        minutes = env.get("SCREEN_IDLE_MINUTES") or DEFAULT_IDLE_MINUTES
        try:
            self.idle_seconds = float(minutes) * 60
        except ValueError:
            raise RunnerError(f"SCREEN_IDLE_MINUTES: not a number: {minutes!r}") from None
        self._lock = threading.Lock()
        self._runners: dict[str, Runner] = {}
        self._opening: dict[str, threading.Lock] = {}
        self._idle_at: dict[str, float] = {}  # device -> monotonic stop time

    # --- The API behind /screens -----------------------------------------

    def open(self, device: str, width: int, height: int, fps: int) -> dict:
        """Start (or reuse) the device's screen and shell; wait until streaming."""
        _check(device)
        with self._open_lock(device):
            # Docker refuses a volume subpath that does not exist.
            (self.root / device / "x11").mkdir(parents=True, exist_ok=True)
            (self.root / device / "run").mkdir(parents=True, exist_ok=True)
            self._ensure(*self._screen_spec(device, width, height, fps))
            self._ensure(*self._shell_spec(device))
            # Builds the per-screen runner (front recovery) once the shell
            # exists: it may exec into the screen, which is now running.
            self.runner(device)
            with self._lock:
                self._idle_at.pop(device, None)
            if not self._wait_ready(device):
                raise ScreenNotReady(
                    f"screen {device} is not streaming yet (Gamescope's node is not up); "
                    "it is left running, try again")
        return {"screen": device, "pipewire": f"{SCREENS_DIR}/{device}/run/pipewire-0"}

    def release(self, device: str) -> dict:
        """Nobody streams from the screen now: stop it if it stays unused."""
        _check(device)
        info = self.docker.inspect(f"couchdogs-screen-{device}")
        if info is None:
            return {"screen": device}
        with self._lock:
            self._idle_at[device] = self.clock() + self.idle_seconds
        log(f"{device}: released, stopping the screen after {self.idle_seconds / 60:g} min unused")
        return {"screen": device}

    def runner(self, device: str) -> Runner:
        """The screen's own runner (apps, front, focus), built on first use."""
        _check(device)
        with self._lock:
            found = self._runners.get(device)
        if found is not None:
            return found
        runner = Runner(self.env, self.docker, self._screen(device), self.padd,
                        clock=self.clock, screen_id=device)
        with self._lock:
            # Two opens at once may both build one: they read the same Docker
            # state, and the first one stays the one padd hears from.
            return self._runners.setdefault(device, runner)

    # --- The 1 s loop ----------------------------------------------------

    def reconcile(self):
        """Stops idle screens, and gives every live device screen its
        reconcile pass (front gone, baselayer, window tags)."""
        with self._lock:
            due = [d for d, at in self._idle_at.items() if self.clock() >= at]
            for device in due:
                del self._idle_at[device]
        for device in due:
            try:
                self._stop(device)
            except DockerError as e:  # one stuck screen must not keep the others up
                log(f"{device}: stopping the idle screen failed: {e}")
        for device in self._live():
            try:
                self.runner(device).reconcile()
            except DockerError as e:
                log(f"{device}: reconcile: {e}")

    def _live(self) -> list[str]:
        """Device screens whose screen container runs (found in Docker, so a
        runner restart picks them up again)."""
        out = []
        for entry in self.docker.list({}):
            name = _name(entry)
            device = name.removeprefix("couchdogs-screen-")
            if (name.startswith("couchdogs-screen-") and entry.get("State") == "running"
                    and DEVICE_RE.fullmatch(device)):
                out.append(device)
        return out

    # --- Containers ------------------------------------------------------

    def _stack(self) -> str:
        stack = (self.env.get("COUCHDOGS_DIR") or "").rstrip("/")
        if not stack:
            raise RunnerError("set COUCHDOGS_DIR in .env (the screen's entry script lives there)")
        return stack

    def _render_node(self) -> str:
        node = self.env.get("RENDER_NODE") or ""
        if not node:
            raise RunnerError("set RENDER_NODE in .env (a device screen needs the GPU)")
        return node

    def _shell_mem(self) -> int:
        raw = self.env.get("SHELL_MEM_LIMIT") or DEFAULT_SHELL_MEM
        try:
            return parse_size(raw)
        except ConfigError:
            raise RunnerError(f"SHELL_MEM_LIMIT: cannot read size {raw!r} (use e.g. 2g)") from None

    def _screen_spec(self, device: str, width: int, height: int, fps: int) -> tuple[str, dict]:
        name = f"couchdogs-screen-{device}"
        stack = self._stack()
        return name, {
            "Image": SCREEN_IMAGE,
            "Hostname": name,
            "Cmd": ["bash", "/usr/local/bin/couchdogs-screen"],
            "Env": [
                # entry.sh's headless branch: no DRM output, no sound card.
                "SCREEN_BACKEND=headless",
                f"SCREEN_RESOLUTION={width}x{height}",
                f"SCREEN_FPS={fps}",
                # For `docker exec` (focus, the readiness check): a new process
                # does not get entry.sh's exports.
                f"XDG_RUNTIME_DIR={RUN_DIR}",
                "DISPLAY=:0",
            ],
            "Labels": {"couchdogs.screen": device, "couchdogs.role": "screen"},
            "HostConfig": {
                # Equal: no swap on top of the cap (shared host).
                "Memory": SCREEN_MEM,
                "MemorySwap": SCREEN_MEM,
                # Xwayland's MIT-SHM needs the clients' IPC namespace (as screen-tv).
                "IpcMode": "host",
                # Gamescope has file capabilities and fails without SYS_NICE.
                "CapAdd": ["SYS_NICE"],
                # The render node only: a headless screen has no HDMI output
                # and no card node, and audio is a null sink inside it.
                "Devices": [_device(self._render_node())],
                "Binds": [f"{stack}/{ENTRY}:/usr/local/bin/couchdogs-screen:ro",
                          "/run/udev:/run/udev:ro"],
                "Mounts": self._mounts(device),
                "Init": True,
                "NetworkMode": "bridge",
            },
        }

    def _shell_spec(self, device: str) -> tuple[str, dict]:
        """The screen's shell: the home screen padd plugs a remote pad into."""
        name = f"couchdogs-{device}-shell"
        stack = self._stack()
        mem = self._shell_mem()
        return name, {
            "Image": SHELL_IMAGE,
            "Hostname": name,
            "Entrypoint": ["bash", "/couchdogs/shell/screen-entry.sh"],
            "Env": [f"RUNNER_URL={RUNNER_URL}/screens/{device}", "DISPLAY=:0"],
            "Labels": {"couchdogs.screen": device, "couchdogs.role": "shell"},
            "HostConfig": {
                "Memory": mem,
                "MemorySwap": mem,
                "IpcMode": "host",
                "Devices": [_device(self._render_node())],
                # Pad nodes padd creates inside (mknod).
                "DeviceCgroupRules": ["c 13:* rmw"],
                # padd's fake-udev sends the "add" uevent on the shell's own
                # netlink socket (compose's `shell` gets this too).
                "CapAdd": ["NET_ADMIN"],
                "Tmpfs": {"/run/udev": "mode=755"},
                "Binds": [f"{stack}/shell:/couchdogs/shell:ro",
                          f"{stack}/{SHELL_HOOK}:/etc/cont-init.d/40-couchdogs-udev.sh:ro"],
                "Mounts": self._mounts(device, tools=True),
                "Init": True,
                "NetworkMode": "bridge",
            },
        }

    @staticmethod
    def _mounts(device: str, tools: bool = False) -> list[dict]:
        mounts = [
            volume_mount(SCREENS_VOLUME, "/tmp/.X11-unix", subpath=f"{device}/x11"),
            volume_mount(SCREENS_VOLUME, RUN_DIR, subpath=f"{device}/run"),
        ]
        if tools:
            mounts.append(volume_mount("couchdogs-tools", "/opt/couchdogs-tools", read_only=True))
        return mounts

    def _ensure(self, name: str, body: dict):
        """Create the container, or start the stopped one: never recreate it,
        so a restarted runner reuses the screen and its volumes."""
        info = self.docker.inspect(name)
        if info is None:
            self.docker.create(name, body)
            self.docker.start(name)
            log(f"started {name}")
        elif not (info.get("State") or {}).get("Running"):
            self.docker.start(name)
            log(f"started {name} again")

    def _stop(self, device: str):
        """Apps first (their 15 s grace), then the shell and the screen.

        Stopped, not removed: the next launch starts the same containers and
        nothing in the volume can be lost.
        """
        apps = self.docker.list({"couchdogs.screen": device})
        for entry in apps:
            if entry.get("State") != "running" or "couchdogs.app" not in (entry.get("Labels") or {}):
                continue
            name = _name(entry)
            self.docker.stop(name, 15)
            self.docker.remove(name)
            self.padd.forget(name)
        shell = f"couchdogs-{device}-shell"
        self.padd.forget(shell)
        for name in (shell, f"couchdogs-screen-{device}"):
            if self.docker.inspect(name) is not None:
                self.docker.stop(name, 15)
        with self._lock:
            self._runners.pop(device, None)
        log(f"{device}: idle screen stopped")

    # --- Readiness and focus ---------------------------------------------

    def _wait_ready(self, device: str) -> bool:
        end = self.clock() + READY_TIMEOUT
        while True:
            if self._ready(device):
                return True
            if self.clock() >= end:
                return False
            self.sleep(POLL)

    def _ready(self, device: str) -> bool:
        """The screen's PipeWire socket exists and Gamescope publishes its node.

        The socket is enough for PipeWire to be up, not for a picture: the
        server captures the node named "gamescope", which is the screen.
        """
        if not (self.root / device / "run" / "pipewire-0").exists():
            return False
        try:
            code, out = self.docker.exec(f"couchdogs-screen-{device}", NODE, timeout=5)
        except DockerError as e:
            log(f"{device}: {e}")
            return False
        return code == 0 and any("node.name" in line and "gamescope" in line
                                 for line in out.splitlines())

    def _screen(self, device: str) -> Screen:
        """The device screen's X11, through `docker exec` in its container:
        unlike the TV's, its socket is not mounted in the runner."""
        name = f"couchdogs-screen-{device}"

        def run(argv, capture_output=True, text=True, timeout=TIMEOUT, env=None):
            try:
                code, out = self.docker.exec(name, [str(a) for a in argv], timeout=timeout)
            except DockerError as e:  # Screen reads it as "the screen is down"
                return subprocess.CompletedProcess(argv, 127, "", str(e))
            return subprocess.CompletedProcess(argv, code, out if capture_output else "", "")

        return Screen(":0", run=run)

    def _open_lock(self, device: str) -> threading.Lock:
        with self._lock:
            return self._opening.setdefault(device, threading.Lock())
