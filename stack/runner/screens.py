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

A join targets a screen, not what a person sees (ADR 0025). A device joins the
TV (M6c step 1) or another device's screen: its stream then shows that screen
(the server switches its source) and its pad is a player there, while its own
screen keeps running behind. The TV shows a device's screen through a viewer
app (viewer.py) and padd's map gets `"tv": <device>` so the TV's pads play
there. Two devices may join each other: a device's screen only ever shows its
own apps, so there is no loop. Refused: joining yourself, a device joining the
TV while the TV shows it, the TV showing a device that joined the TV.

The joins live here; padd gets the whole map on every change and every second,
and the server asks `source` once a second per stream, so a restart of either
side converges instead of drifting. Home on the device or releasing its screen
ends its join, and so does the target screen stopping. A screen opened as a
test (label `couchdogs.test`) is never offered and cannot be joined: a test
screen would otherwise sit on every home in the house. A watched screen is not
stopped for being idle.
"""
import random
import re
import socket
import subprocess
import threading
import time
import unicodedata
from pathlib import Path
from typing import Mapping

from dockerapi import Docker, DockerError
from focus import TIMEOUT, Screen
from install import Installer
from sizes import ConfigError, parse_size
from runner import Runner, RunnerError, log
from images import core_image
from viewer import VIEWER_APP
from settings import Settings
from spec import RUN_DIR, SCREENS_VOLUME, gpu_requests, volume_mount

# d + the first 12 hex chars of sha256 of the client certificate's DER
# (global constraints). Never build a container name, path or URL from
# anything else: the server sends the device id in a request body.
DEVICE_RE = re.compile(r"^d[0-9a-f]{12}$")
# Where the runner mounts the shared volume; the server sees the same paths
# under /run/couchdogs-screens (compose mounts it into both).
SCREENS_DIR = "/run/couchdogs-screens"
RUNNER_URL = "http://runner:8980"
SCREEN_MEM = 1024**3
DEFAULT_SHELL_MEM = "2g"
DEFAULT_IDLE_MINUTES = 30
READY_TIMEOUT = 30  # s: a cold screen starts PipeWire and Gamescope in a few
POLL = 0.2
# The TV's PipeWire socket as the server sees it: compose mounts the TV's
# runtime volume there, read-only. A device joined to another device is
# captured through that screen's own socket (SCREENS_DIR, below).
TV_PIPEWIRE = "/run/couchdogs-tv/pipewire-0"
NODE = ["pw-cli", "ls", "Node"]  # Gamescope's node.name is "gamescope" (session_manager.hpp)
# The TV screen's container has no XDG_RUNTIME_DIR (compose sets none; its
# entry exports it only for its own processes), so a bare exec of pw-cli fails
# with "Host is down" and the TV never looked ready to join. Device screens get
# it in their container env.
TV_NODE = ["env", f"XDG_RUNTIME_DIR={RUN_DIR}", *NODE]
TV_SCREEN = "couchdogs-screen-tv-1"  # compose project couchdogs, service screen-tv
# How long a "this screen has a picture" answer is reused: every home poll and
# join asks, and each check is a docker exec.
TV_READY_CACHE = 2.0
# A device's name as the server sends it (the paired client's name): shown on
# the TV as text, kept as a container label.
NAME_MAX = 64
NAME_LABEL = "couchdogs.name"
TV_NAME = "The TV"
# A screen opened for a test (the server sends "test": true) carries this
# label: no join list shows it and no device can join it (ADR 0025). It is set
# at create like the name, so a reused screen keeps what it was opened as.
TEST_LABEL = "couchdogs.test"
# Where the runner keeps its settings (`DATA_DIR/runner` in compose).
STATE_DIR = "/state"
# A toast is one short exec (the overlay returns once its window shows);
# bounded so a stuck screen cannot hold a join or leave for long.
TOAST_SECONDS = 4
TOAST_TIMEOUT = 5
# The "ask the starter" prompt: how long it stays up, and how long the member's
# home keeps showing the outcome.
ASK_SECONDS = 20
ASK_OUTCOME_SECONDS = 10
ACTIONS = {"home": "go Home", "quit": "quit"}


def clean_name(raw) -> str | None:
    """The name to show, or None: control and format characters removed (a
    newline, a bidi override), stripped, at most NAME_MAX characters."""
    if not isinstance(raw, str):
        return None
    text = "".join(ch for ch in raw if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Cn"))
    return text.strip()[:NAME_MAX].strip() or None


def _title(device: str, labels: dict) -> str:
    return labels.get(NAME_LABEL) or f"Device {device[-4:]}"


class ScreenError(Exception):
    """A /screens request the caller got wrong: 400."""


class ScreenUnavailable(Exception):
    """A join to a screen that has no picture now (the TV's Gamescope is
    down): 409, the device stays home."""


class SharedDenied(Exception):
    """A member may not do that on the shared screen (shared_control is
    "starter" and it is not the controller): 403, the message names who may."""


class _Ask:
    """One member's request to the starter. `state` is waiting, then allowed
    or refused; the outcome stays visible until `until`."""

    def __init__(self, ident: int, member: str, screen: str, action: str,
                 front: str | None, title: str | None, deadline: float):
        self.id = ident
        self.member = member
        self.screen = screen
        self.action = action
        self.front = front  # the app asked about; a different front later is left alone
        self.title = title
        self.deadline = deadline
        self.state = "waiting"
        self.until = 0.0


class NoSuchScreen(Exception):
    """A join or source for a device with no open screen: 404."""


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


def _thread(fn):
    threading.Thread(target=fn, daemon=True).start()


class Screens:
    def __init__(self, env: Mapping[str, str], docker: Docker, padd,
                 clock=time.time, sleep=time.sleep, spawn=_thread,
                 budget_lock: threading.Lock | None = None, tv: Runner | None = None,
                 settings: Settings | None = None, ask_base: int | None = None,
                 installer: Installer | None = None):
        self.env = env
        self.settings = settings or Settings(Path(env.get("STATE_DIR") or STATE_DIR) / "settings.json")
        self.docker = docker
        self.padd = padd
        self.clock = clock
        self.sleep = sleep
        # Each idle stop runs on its own thread: its 15 s-per-container grace
        # must not hold up the other screens (or the TV, in api.py).
        self.spawn = spawn
        # Shared by every Runner (see Runner.__init__).
        self.budget_lock = budget_lock or threading.Lock()
        self.root = Path(env.get("SCREENS_DIR") or SCREENS_DIR)
        minutes = env.get("SCREEN_IDLE_MINUTES") or DEFAULT_IDLE_MINUTES
        try:
            self.idle_seconds = float(minutes) * 60
        except ValueError:
            raise RunnerError(f"SCREEN_IDLE_MINUTES: not a number: {minutes!r}") from None
        self._lock = threading.Lock()
        self._runners: dict[str, Runner] = {}
        self._opening: dict[str, threading.Lock] = {}
        self._idle_at: dict[str, float] = {}  # device -> stop time
        # device -> when its owner left (release). Not derived from _idle_at:
        # a watched or joined screen's deadline moves while its owner is away.
        self._left_at: dict[str, float] = {}
        # Screens whose idle deadline has been decided: one opened here (its
        # stream owns it) or one found running at start (armed once).
        self._seen: set[str] = set()
        self._network_name: str | None = None
        self._joins: dict[str, str] = {}  # device -> the screen it joined
        # "tv" or a device -> (checked at, has a picture)
        self._pictures: dict[str, tuple[float, bool]] = {}
        # The TV's runner: it shows a device's screen (tv_join).
        self.tv = tv
        # One installer for the whole household: an image belongs to the house,
        # not to a screen, so a device's store sees the TV's queue. The TV's
        # runner has one; a runner without a TV makes its own here.
        self.installer = installer or (tv.installer if tv is not None else Installer(env, docker))
        # A TV join checks the other way first: one at a time, so two at once
        # cannot make a cycle. Device to device needs no such check (a device
        # screen only ever shows its own apps, ADR 0025).
        self._cycle_lock = threading.Lock()
        # Asks by the screen they are about (one at a time per screen), and the
        # numbering of prompts. A prompt goes up and comes down on spawned
        # threads; _prompt_lock keeps a late "up" from outliving its "clear".
        self._asks: dict[str, _Ask] = {}
        # Random start, not 1: padd holds a prompt by id and ignores the same
        # id again, so a restarted runner counting from 1 could collide with
        # a prompt padd still has from before the restart.
        self._ask_seq = random.randrange(1, 2**31) if ask_base is None else ask_base
        self._prompt_lock = threading.Lock()
        if tv is not None:
            tv.join_ok = lambda on: self._join_ok("tv", on)

    # --- The API behind /screens -----------------------------------------

    def open(self, device: str, width: int, height: int, fps: int, name=None,
             test: bool = False) -> dict:
        """Start (or reuse) the device's screen and shell; wait until streaming.

        `name` (the paired client's) and `test` (a screen no join list may
        offer, ADR 0025) are kept as the screen's labels at create: a reused
        screen keeps its first ones."""
        _check(device)
        with self._open_lock(device):
            with self._lock:
                self._seen.add(device)
            # Docker refuses a volume subpath that does not exist.
            (self.root / device / "x11").mkdir(parents=True, exist_ok=True)
            (self.root / device / "run").mkdir(parents=True, exist_ok=True)
            self._ensure(*self._screen_spec(device, width, height, fps,
                                           clean_name(name), test))
            self._ensure(*self._shell_spec(device), replace_old=True)
            # Builds the per-screen runner (front recovery) once the shell
            # exists: it may exec into the screen, which is now running.
            self.runner(device)
            # The screen is in use from here: /screens pops the idle deadline,
            # also for a screen this runner found already running. The server
            # re-asks while a stream runs, so a runner restart can no longer
            # stop a screen under a player (Important I1).
            with self._lock:
                self._idle_at.pop(device, None)
                self._left_at.pop(device, None)
            if not self._wait_ready(device):
                # Left running for a retry, but if the client gives up nobody
                # releases it: no screen may stay up forever.
                with self._lock:
                    self._idle_at[device] = self.clock() + self.idle_seconds
                raise ScreenNotReady(
                    f"screen {device} is not streaming yet (Gamescope's node is not up); "
                    "it is left running, try again")
        return {"screen": device, "pipewire": f"{SCREENS_DIR}/{device}/run/pipewire-0"}

    def release(self, device: str) -> dict:
        """Nobody streams from the screen now: stop it if it stays unused.

        Ends the device's join too, so a reconnect lands on its own home. A
        TV showing the device stays on it while an app runs there (the TV
        plays on, ADR 0019), but goes Home when only the device's home is
        left: nobody wants it, and a TV left on it shows a picture that
        never moves.
        """
        _check(device)
        self._leave(device)
        if self._watching() == device and self.runner(device).front() is None:
            self._tv_runner().go_home()
            self._drop_asks_by("tv")
            self._send_joins()
            log(f"tv: {device} left, back to the TV's home")
            self.toast("tv", f"{self._display(device)} left")
        info = self.docker.inspect(f"couchdogs-screen-{device}")
        if info is None:
            self._starter_gone(device)
            return {"screen": device}
        with self._lock:
            now = self.clock()
            self._idle_at[device] = now + self.idle_seconds
            self._left_at[device] = now
        self._starter_gone(device)
        log(f"{device}: released, stopping the screen after {self.idle_seconds / 60:g} min unused")
        return {"screen": device}

    # --- Joining another screen (M6c step 1, ADR 0025) -------------------

    def join(self, device: str, screen: str) -> dict:
        """The device sees and plays on `screen` (the TV or another device's
        screen) until its Home or release."""
        _check(device)
        self._known(device)
        if screen == "tv":
            # The pad would move to the TV while the stream stays on the
            # device's own screen (the server cannot capture a TV with no
            # picture).
            if not self._tv_has_picture():
                raise ScreenUnavailable("the TV is not on")
            with self._cycle_lock:
                if self._watching() == device:
                    # The TV would show this device showing the TV.
                    raise ScreenUnavailable("the TV shows this device's screen now")
        else:
            self._joinable_device(device, screen)
        with self._lock:
            changed = self._joins.get(device) != screen
            self._joins[device] = screen
        log(f"{device}: joined {self._display(screen)}")
        self._send_joins()
        # After the locks are released: the toast is an exec.
        if changed:  # a double press in the shell must not announce twice
            self.toast(screen, f"{self._display(device)} joined")
        return self.home(device)

    def _joinable_device(self, device: str, target: str):
        """Refuse a join to a screen that is not there to join (400), or one
        with no picture now (409). Two devices may join each other: a device
        screen only ever shows its own apps (ADR 0025)."""
        if not isinstance(target, str) or not DEVICE_RE.fullmatch(target):
            raise ScreenError(f"unknown screen: {target!r}")
        if target == device:
            raise ScreenError("a device cannot join its own screen")
        labels = self._live_entries().get(target)
        if labels is None:
            raise ScreenError(f"no open screen for {target}")
        if TEST_LABEL in labels:
            raise ScreenError("a test screen cannot be joined")
        if not self._has_picture(target, lambda: self._ready(target)):
            raise ScreenUnavailable("that screen has no picture now")

    def source(self, device: str) -> dict:
        """The screen the device's stream shows, for the server's poll."""
        _check(device)
        self._known(device)
        with self._lock:
            joined = self._joins.get(device)
        if joined == "tv":
            return {"screen": "tv", "pipewire": TV_PIPEWIRE}
        if joined is not None:
            return {"screen": joined, "pipewire": f"{SCREENS_DIR}/{joined}/run/pipewire-0"}
        return {"screen": device, "pipewire": f"{SCREENS_DIR}/{device}/run/pipewire-0"}

    def home(self, device: str) -> dict:
        """The device shell's page: its apps, and the screens it can join."""
        return self._with_joins(device, self.runner(device).state())

    def go_home(self, device: str) -> dict:
        """Home on the device (Guide, from padd): leave any join, shell in front."""
        _check(device)
        self._leave(device)
        return self._with_joins(device, self.runner(device).go_home())

    def _with_joins(self, device: str, state: dict) -> dict:
        with self._lock:
            joined = self._joins.get(device)
        return {**state, "join": self._device_joins(device), "joined": joined,
                **self._sharing(device, with_setting=False)}

    def _device_joins(self, device: str) -> list[dict]:
        """The screens this home offers, in one shape: the TV first while it
        has a picture, then every other live device screen with one, by title.
        A test screen is never offered, and never the device's own screen."""
        offered = []
        # Not while the TV shows this device: it would see itself (join refuses).
        if self._tv_has_picture() and self._watching() != device:
            offered.append({"screen": "tv", "title": TV_NAME,
                            "front_title": self.tv.front_title() if self.tv else None,
                            "away_minutes": None})
        live = [(other, labels) for other, labels in self._live_entries().items()
                if other != device and TEST_LABEL not in labels]
        for other, labels in sorted(live, key=lambda item: (_title(*item).lower(), item[0])):
            if not self._has_picture(other, lambda d=other: self._ready(d)):
                continue
            offered.append({"screen": other, "title": _title(other, labels),
                            "front_title": self.runner(other).front_title(),
                            "away_minutes": self._away_minutes(other)})
        return offered

    def _away_minutes(self, device: str) -> int | None:
        """Whole minutes since the device's screen was released, or None while
        its owner is connected (and for the TV, which is always there). A
        released screen keeps running for SCREEN_IDLE_MINUTES with real
        content, so its home tile says how long the owner has been away."""
        if device == "tv":
            return None
        with self._lock:
            left_at = self._left_at.get(device)
        if left_at is None:  # here, or found running at start: not known
            return None
        return max(0, int((self.clock() - left_at) // 60))

    def _tv_has_picture(self) -> bool:
        """The TV's PipeWire publishes Gamescope's node, checked like a device
        screen's (_ready)."""
        def check() -> bool:
            try:
                code, out = self.docker.exec(TV_SCREEN, TV_NODE, timeout=5)
            except DockerError as e:
                log(f"tv: {e}")
                return False
            return code == 0 and any("node.name" in line and "gamescope" in line
                                     for line in out.splitlines())
        return self._has_picture("tv", check)

    def _has_picture(self, key: str, check) -> bool:
        """check() for screen `key`, reused for TV_READY_CACHE seconds."""
        now = self.clock()
        with self._lock:
            cached = self._pictures.get(key)
        if cached is not None and 0 <= now - cached[0] < TV_READY_CACHE:
            return cached[1]
        ready = check()
        with self._lock:
            self._pictures[key] = (now, ready)
        return ready

    # --- The TV joins a device's screen (M6c step 2) ---------------------

    def _tv_runner(self) -> Runner:
        if self.tv is None:
            raise RunnerError("this runner has no TV")
        return self.tv

    def _watching(self) -> str | None:
        """The device the TV shows, or None (also when Docker does not answer)."""
        if self.tv is None:
            return None
        try:
            return self.tv.watching()
        except DockerError as e:
            log(f"tv: {e}")
            return None

    def tv_home(self) -> dict:
        """The TV shell's page: its apps, and the device screens it can show."""
        tv = self._tv_runner()
        state = tv.state()
        with self._lock:
            joined_tv = {d for d, s in self._joins.items() if s == "tv"}
        offered = []
        for device, labels in sorted(self._live_entries().items(),
                                     key=lambda item: (_title(*item).lower(), item[0])):
            if device in joined_tv:
                continue  # it shows the TV: the TV would show itself
            if TEST_LABEL in labels:
                continue  # a test screen is never offered (ADR 0025)
            if self._has_picture(device, lambda d=device: self._ready(d)):
                offered.append({"screen": device, "title": _title(device, labels),
                                "front_title": self.runner(device).front_title(),
                                "away_minutes": self._away_minutes(device)})
        return {**state, "join": offered, "joined": self._watching(), **self._sharing("tv")}

    def tv_join(self, device: str) -> dict:
        """The TV shows the device's screen, its pads play there, until TV Home."""
        _check(device)
        self._known(device)
        tv = self._tv_runner()
        with self._cycle_lock:
            with self._lock:
                joined = self._joins.get(device)
            if joined == "tv":
                raise ScreenUnavailable("this device has joined the TV: it shows the TV now")
            if TEST_LABEL in (self._live_entries().get(device) or {}):
                raise ScreenError("a test screen cannot be joined")
            if not self._has_picture(device, lambda: self._ready(device)):
                raise ScreenUnavailable("that screen has no picture now")
            tv.watch(device)
        log(f"tv: showing {device}")
        self._send_joins()
        self.toast(device, f"{TV_NAME} joined")
        return self.tv_home()

    def tv_go_home(self) -> dict:
        """Home on the TV (Guide on a TV pad, the page's Back): ends watching."""
        watched = self._watching()
        self._tv_runner().go_home()
        self._drop_asks_by("tv")
        self._send_joins()
        if watched is not None:
            self.toast(watched, f"{TV_NAME} left")
        return self.tv_home()

    def _leave(self, device: str):
        with self._lock:
            left = self._joins.pop(device, None)
        self._drop_asks_by(device)
        if left is not None:
            log(f"{device}: left {self._display(left)}")
            self._send_joins()
            self.toast(left, f"{self._display(device)} left")

    def _drop_stopped_joins(self, live: list[str]):
        """A join to a device screen that stopped is over: there is no picture
        to show, its pads would play in a container that is gone, and the
        owner is back on its own screen. No toast: the screen it would go to
        is the one that stopped."""
        with self._lock:
            gone = [(d, s) for d, s in self._joins.items() if s != "tv" and s not in live]
            for device, _ in gone:
                del self._joins[device]
        for device, target in gone:
            log(f"{device}: {target}'s screen stopped, back home")
            self._drop_asks_by(device)
        if gone:
            self._send_joins()

    def _send_joins(self):
        with self._lock:
            joins = dict(self._joins)
        watched = self._watching()
        if watched is not None:
            joins["tv"] = watched
        self.padd.joins(joins)

    def _join_ok(self, frm: str, on: str) -> bool:
        """Whether `frm` could join `on` now, for a busy launch: the TV and a
        device with a picture can join each other, and so can two devices with
        a picture (ADR 0025). A test screen is never offered."""
        try:
            if frm == on:
                return False
            if on == "tv":  # only a device joins the TV
                return frm != "tv" and self._watching() != frm and self._tv_has_picture()
            labels = self._live_entries().get(on) if DEVICE_RE.fullmatch(on) else None
            if labels is None or TEST_LABEL in labels:
                return False
            if frm == "tv":
                with self._lock:
                    shows_tv = self._joins.get(on) == "tv"  # it shows the TV: no cycle
                if shows_tv:
                    return False
            return self._has_picture(on, lambda: self._ready(on))
        except Exception as e:  # noqa: BLE001  a refusal's detail must not turn into a 500
            log(f"join check {frm} -> {on}: {e}")
        return False

    def _known(self, device: str):
        """A device screen this runner opened or found running."""
        with self._lock:
            if device not in self._runners:
                raise NoSuchScreen(f"no screen for {device}")

    def runner(self, device: str) -> Runner:
        """The screen's own runner (apps, front, focus), built on first use."""
        _check(device)
        with self._lock:
            found = self._runners.get(device)
        if found is not None:
            return found
        runner = Runner(self.env, self.docker, self._screen(device), self.padd,
                        clock=self.clock, screen_id=device, budget_lock=self.budget_lock,
                        installer=self.installer)
        runner.join_ok = lambda on, d=device: self._join_ok(d, on)
        with self._lock:
            # Two opens at once may both build one: they read the same Docker
            # state, and the first one stays the one padd hears from.
            return self._runners.setdefault(device, runner)

    # --- The Store (M7a): the household's, from any screen ---------------

    def store(self, device: str) -> dict:
        """The catalogue, asked from `device`'s shell.

        The device is checked like every screen path, but needs no open screen:
        the store is the household's, and its apps run on any screen.
        """
        _check(device)
        return self._tv_runner().store()

    def install(self, device: str, app_id: str) -> dict:
        _check(device)
        log(f"{device}: installing {app_id}")
        return self._tv_runner().install(app_id)

    def remove_app(self, device: str, app_id: str) -> dict:
        _check(device)
        log(f"{device}: removing {app_id}")
        return self._tv_runner().remove_app(app_id)

    # --- Shared screens (M6c3) -------------------------------------------

    def _present(self, device: str) -> bool:
        """A device is there until its screen is released (the TV always is)."""
        with self._lock:
            return device == "tv" or device not in self._idle_at

    def members(self, screen: str) -> list[str]:
        """Who else is on `screen` ("tv" or a device), in join order: the
        devices that joined it and have not left it, plus "tv" when the TV
        shows it. The starter is not a member."""
        with self._lock:
            joined = [d for d, s in self._joins.items() if s == screen]
        members = [d for d in joined if self._present(d)]
        if screen != "tv" and self._watching() == screen:
            members.append("tv")
        return members

    def controller(self, screen: str) -> str:
        """Who may act on `screen` now: the one that opened it (the TV for its
        own), and after the starter's release the first member."""
        if self._present(screen):
            return screen
        members = self.members(screen)
        return members[0] if members else screen

    def _sharing(self, screen: str, with_setting: bool = True) -> dict:
        """The shared-screen part of a home. `ask` is the pending control
        request of this screen as a member (see _ask_of); `shared_control` is
        the household's setting and only the TV's home carries it."""
        runner = self.tv if screen == "tv" else self.runner(screen)
        out = {"members": [{"screen": m, "title": self._display(m)}
                           for m in self.members(screen)],
               "controller": self.controller(screen),
               "front_title": runner.front_title() if runner else None,
               "ask": self._ask_of(screen)}
        if with_setting:
            out["shared_control"] = self.settings.shared_control
        return out

    def _display(self, screen: str) -> str:
        """The name shown for a screen: the TV's, or the device's label."""
        if screen == "tv":
            return TV_NAME
        try:
            info = self.docker.inspect(f"couchdogs-screen-{screen}")
        except DockerError as e:
            log(f"{screen}: {e}")
            info = None
        return _title(screen, ((info or {}).get("Config") or {}).get("Labels") or {})

    def toast(self, screen: str, text: str):
        """Show `text` over the app on that screen for a few seconds, on its own
        thread (as the idle stops): a stuck screen must not hold up a join, a
        leave or the 1 s pass. Never raises: a toast is a courtesy, and the
        join or leave it announces has already happened."""
        self.spawn(lambda: self._toast(screen, text))

    def _toast(self, screen: str, text: str):
        # One overlay window per screen, and a toast replaces whatever shows:
        # it must never replace a question the starter has to answer. Under
        # the prompt lock so a prompt cannot go up between the check and the
        # exec (the lock is held for at most one exec, TOAST_TIMEOUT).
        with self._prompt_lock:
            with self._lock:
                ask = self._asks.get(screen)
                if ask is not None and ask.state == "waiting":
                    log(f"{screen}: toast dropped, a question is up: {text}")
                    return
            self._overlay(screen, ["toast", text, str(TOAST_SECONDS)], "toast")

    def _overlay(self, screen: str, args: list[str], what: str) -> bool:
        """Run `couchdogs-overlay <args>` in that screen's container (argv, so
        no text is ever a shell string). Never raises: the overlay is a
        courtesy, and what it announces has already happened. True when it
        exited 0 (a prompt needs to know it is really on screen)."""
        name = TV_SCREEN if screen == "tv" else f"couchdogs-screen-{screen}"
        try:
            code, out = self.docker.exec(name, ["couchdogs-overlay", *args], timeout=TOAST_TIMEOUT)
        except Exception as e:  # noqa: BLE001  nothing may undo a join or an action
            log(f"{screen}: {what} failed: {e}")
            return False
        if code != 0:
            log(f"{screen}: {what} exited {code}: {out.strip()[:200]}")
            return False
        return True

    def set_shared_control(self, value) -> dict:
        try:
            self.settings.set_shared_control(value)
        except ValueError as e:
            raise ScreenError(str(e)) from None
        except OSError as e:
            raise ScreenNotReady(f"cannot save the setting: {e}") from None
        log(f"shared_control set to {value}")
        return self.tv_home()

    # --- Acting on a shared screen, and asking (M6c3) -------------------

    def shared(self, member: str, screen: str, action: str) -> dict:
        """`member` wants Home or Quit on `screen`. It is a device on that
        screen or offered it on the Join page, or "tv" for a device screen the
        TV shows or could show. What happens follows the household's setting:
        `everyone` does it; `starter` only for the controller; `ask` for the
        controller too, and for anyone else puts a question to the starter.
        Answers {"done": action} or {"asked": True}. When someone other than
        the controller acts, the screen is told who did it (a toast): the
        players would otherwise see their game vanish with no explanation."""
        if action not in ACTIONS:
            raise ScreenError(f"unknown action: {action!r} (expected home or quit)")
        for who in (member, screen):
            if who != "tv":
                _check(who)
        if not self._may_act_on(member, screen):
            raise ScreenUnavailable(f"{self._display(screen)}'s screen is not offered to {self._display(member)}")
        controller = self.controller(screen)
        mode = self.settings.shared_control
        if mode == "everyone" or member == controller:
            toast = None if member == controller else self._what_happened(member, screen, action)
            self._act(screen, action)
            if toast:
                self.toast(screen, toast)
            return {"done": action}
        if mode == "starter":
            raise SharedDenied(f"only {self._display(controller)} can {ACTIONS[action]} on this screen")
        return self._ask(member, screen, action)

    def _what_happened(self, actor: str, screen: str, action: str) -> str | None:
        """The toast for `actor`'s Home or Quit on `screen`, worked out before
        the action (the front is gone after it); None when nothing happens
        (Quit with nothing running)."""
        name = self._display(actor)
        runner = self._runner_of(screen)
        front = runner.front()
        if action == "home" or front == VIEWER_APP:
            return f"{name} went Home"
        if front is None:
            return None
        title = runner.front_title()
        return f"{name} quit {title}" if title else f"{name} quit the app"

    def _may_act_on(self, actor: str, screen: str) -> bool:
        """Whether `actor` may use the shared actions on `screen`: it is on it
        already, or the screen is offered to it now (on its Join page), so Home
        and Quit work without joining first. A screen is never its own actor's
        shared screen, and a device this runner never opened is nobody."""
        if actor in self.members(screen):
            return True
        if actor != "tv":
            with self._lock:
                if actor not in self._runners:
                    return False
        return self._join_ok(actor, screen)

    def _runner_of(self, screen: str) -> Runner:
        return self._tv_runner() if screen == "tv" else self.runner(screen)

    def _act(self, screen: str, action: str):
        """Home brings the screen to its home; Quit stops the app in front (the
        viewer counts: the TV watching a device goes home)."""
        runner = self._runner_of(screen)
        if action == "quit":
            front = runner.front()
            if front is None:
                return
            if front == VIEWER_APP:
                return self.tv_go_home()
            runner.stop(front)
        elif screen == "tv":
            self.tv_go_home()
        else:
            runner.go_home()

    def _ask(self, member: str, screen: str, action: str) -> dict:
        runner = self._runner_of(screen)
        front = runner.front()
        if front is None:
            return {"done": action}  # nothing to quit and already home: nobody to ask
        title = runner.front_title()
        with self._lock:
            current = self._asks.get(screen)
            if current is not None and current.state == "waiting":
                raise ScreenUnavailable("already asking: the starter has a question to answer first")
            self._ask_seq += 1
            ask = _Ask(self._ask_seq, member, screen, action, front, title,
                       self.clock() + ASK_SECONDS)
            self._asks[screen] = ask
        text = f"{self._display(member)} wants to {ACTIONS[action]}"
        if action == "quit" and front == VIEWER_APP:
            # The viewer's id is no title: say what quitting it means.
            watched = self._watching() if screen == "tv" else None
            text = (f"{self._display(member)} wants to stop watching {self._display(watched)}"
                    if watched else f"{self._display(member)} wants to go Home")
        elif action == "quit" and title:
            text += f" {title}"
        log(f"{member} asks to {action} on {screen} (ask {ask.id})")
        self.spawn(lambda: self._prompt_up(ask, text))
        return {"asked": True}

    def _prompt_up(self, ask: _Ask, text: str):
        # Under the prompt lock and only while still waiting: an answer that
        # came first has already queued the clear, which must come last. The
        # lock stays held across the overlay exec and the padd call: releasing
        # it between them would let a clear slip in and then be undone by the
        # padd arm, leaving A and B muted. The cost is bounded: one exec
        # (TOAST_TIMEOUT) plus padd's own short timeout, and a toast waits
        # behind it, which is what we want.
        shown = False
        with self._prompt_lock:
            with self._lock:
                if ask.state != "waiting":
                    return
            # Show first, arm padd only for a question that is on screen: padd
            # takes the starter's A and B for it, so an invisible prompt would
            # turn the next in-game A into a "yes" nobody asked for.
            shown = self._overlay(ask.screen, ["prompt", text, str(ASK_SECONDS)], "prompt")
            if shown:
                try:
                    self.padd.prompt(ask.screen, ask.id)
                except Exception as e:  # noqa: BLE001
                    log(f"{ask.screen}: padd prompt failed: {e}")
        if not shown:
            # Outside the lock: finishing queues the clear, which takes it.
            log(f"{ask.screen}: could not show the question for ask {ask.id}; refused")
            self._finish(ask.screen, ask.id, "refused")

    def _prompt_down(self, screen: str):
        def clear():
            with self._prompt_lock:
                # A newer ask already owns the screen's prompt (its "up"
                # replaced ours or is about to): this clear is stale.
                with self._lock:
                    current = self._asks.get(screen)
                    if current is not None and current.state == "waiting":
                        return
                try:
                    self.padd.prompt(screen, None)
                except Exception as e:  # noqa: BLE001
                    log(f"{screen}: padd prompt clear failed: {e}")
                self._overlay(screen, ["clear"], "prompt clear")
        self.spawn(clear)

    def _finish(self, screen: str, ident: int | None, state: str) -> _Ask | None:
        """End the waiting ask on `screen` (the one with id `ident`, or any):
        None when there is none, or the id is another's (a late answer)."""
        with self._lock:
            ask = self._asks.get(screen)
            if ask is None or ask.state != "waiting" or (ident is not None and ask.id != ident):
                return None
            ask.state = state
            ask.until = self.clock() + ASK_OUTCOME_SECONDS
        self._prompt_down(screen)
        log(f"ask {ask.id} on {screen}: {state}")
        return ask

    def answer(self, screen: str, ident, yes: bool) -> None:
        """The starter's pad answered the prompt (padd's POST /answer). A stale
        or wrong id, or an answer for a screen with no prompt, does nothing."""
        if isinstance(ident, bool) or not isinstance(ident, int):
            return
        ask = self._finish(screen, ident, "allowed" if yes else "refused")
        if ask is not None and yes:
            self.spawn(lambda: self._run_ask(ask))

    def _run_ask(self, ask: _Ask):
        try:
            if ask.action == "quit" and self._runner_of(ask.screen).front() != ask.front:
                log(f"ask {ask.id}: the front changed meanwhile, nothing to quit")
                return
            self._act(ask.screen, ask.action)
        except Exception as e:  # noqa: BLE001  the answer was given: log, never raise
            log(f"ask {ask.id}: {ask.action} failed: {e}")

    def _starter_gone(self, screen: str):
        """The screen's starter was released. If the member that asked is the
        controller now, the action runs without a prompt; otherwise nobody
        who could answer is left. Either way the prompt comes down."""
        with self._lock:
            ask = self._asks.get(screen)
            member = ask.member if ask is not None and ask.state == "waiting" else None
        if member is None:
            return
        if self.controller(screen) == member:
            ask = self._finish(screen, ask.id, "allowed")
            if ask is not None:
                self.spawn(lambda: self._run_ask(ask))
        else:
            self._finish(screen, ask.id, "refused")

    def _drop_asks_by(self, member: str):
        """A member that left asks nothing: its question comes down."""
        with self._lock:
            gone = [s for s, a in self._asks.items() if a.member == member and a.state == "waiting"]
            for screen in gone:
                # A final state first: a queued "up" for this ask must skip.
                self._asks[screen].state = "refused"
                del self._asks[screen]
        for screen in gone:
            log(f"{member} left while asking on {screen}")
            self._prompt_down(screen)

    def _expire_asks(self):
        now = self.clock()
        with self._lock:
            late = [(s, a.id) for s, a in self._asks.items()
                    if a.state == "waiting" and now >= a.deadline]
            for screen in [s for s, a in self._asks.items() if a.state != "waiting" and now >= a.until]:
                del self._asks[screen]
        for screen, ident in late:
            self._finish(screen, ident, "refused")

    def _ask_of(self, member: str) -> dict | None:
        """The member's own request as its home shows it: waiting, then the
        outcome for ASK_OUTCOME_SECONDS."""
        now = self.clock()
        with self._lock:
            for ask in self._asks.values():
                if ask.member == member and (ask.state == "waiting" or now < ask.until):
                    return {"screen": ask.screen, "action": ask.action, "state": ask.state}
        return None

    # --- The 1 s loop ----------------------------------------------------

    def reconcile(self):
        """Arms idle timers for screens found running, stops the due ones, and
        gives every live device screen its pass (front gone, baselayer, tags).

        The TV never calls this on its own tick (api.screens_forever does): an
        idle stop waits up to 15 s per container, and the TV's pass is what
        brings the shell back and keeps padd's front fresh.
        """
        self._expire_asks()
        live = self._live()
        self._drop_stopped_joins(live)
        now = self.clock()
        watched = self._watching()
        if watched is not None and watched not in live:
            # The viewer keeps running when the screen's PipeWire goes away,
            # so this is what brings the TV home.
            log(f"tv: {watched}'s screen stopped, back to the TV's home")
            try:
                self._tv_runner().go_home()
            except DockerError as e:
                log(f"tv: {e}")
            watched = None
        with self._lock:
            if watched is not None and watched in self._idle_at:
                # Shown on the TV: in use even with no stream of its own.
                self._idle_at[watched] = now + self.idle_seconds
            for joiner, target in self._joins.items():
                if target in self._idle_at and joiner not in self._idle_at:
                    # A connected device plays there: in use the same way.
                    self._idle_at[target] = now + self.idle_seconds
            for device in live:
                if device not in self._seen:
                    # A runner restart loses the in-memory deadline, so every
                    # screen found running is armed once. A screen in use is
                    # not lost to it: the server asks for that screen again
                    # every few minutes while its stream runs, and /screens
                    # clears this deadline (Important I1). A screen nobody
                    # comes back for still has to stop one day.
                    self._seen.add(device)
                    self._idle_at.setdefault(device, now + self.idle_seconds)
                    log(f"{device}: found running, stopping it after "
                        f"{self.idle_seconds / 60:g} min unused")
            due = [(d, at) for d, at in self._idle_at.items() if now >= at]
        for device, at in due:
            self.spawn(lambda d=device, a=at: self._stop_if_still_idle(d, a))
        stopping = {device for device, _ in due}
        # The whole map every second: a padd restart gets it back at once.
        self._send_joins()
        for device in live:
            if device in stopping:
                continue  # its runner goes with the stop
            try:
                self.runner(device).reconcile()
            except DockerError as e:
                log(f"{device}: reconcile: {e}")

    def _live(self) -> list[str]:
        """Device screens whose screen container runs (found in Docker, so a
        runner restart picks them up again)."""
        return list(self._live_entries())

    def _live_entries(self) -> dict[str, dict]:
        """_live() with each screen container's labels."""
        out = {}
        for entry in self.docker.list({}):
            name = _name(entry)
            device = name.removeprefix("couchdogs-screen-")
            if (name.startswith("couchdogs-screen-") and entry.get("State") == "running"
                    and DEVICE_RE.fullmatch(device)):
                out[device] = entry.get("Labels") or {}
        return out

    # --- Containers ------------------------------------------------------

    def _render_node(self) -> str:
        node = self.env.get("RENDER_NODE") or ""
        if not node:
            raise RunnerError("set RENDER_NODE in .env (a device screen needs the GPU)")
        return node

    def _card_node(self) -> str:
        """The GPU's primary DRM node, next to the render node.

        Headless Gamescope still creates a Vulkan device from the primary node,
        and aborts with "physical device has no primary node" / "Failed to
        create backend." when the container has only the render node (H1, seen
        on the host). It never modesets and never takes DRM master, so the card
        node being in a device screen does not take the TV's output.

        CARD_NODE first; DRI_CARD is what compose gives the TV screen for the
        same node (its example value is /dev/dri/card0), so an install that
        already works needs no new setting.
        """
        return (self.env.get("CARD_NODE") or self.env.get("DRI_CARD")
                or "/dev/dri/card0")

    def _shell_mem(self) -> int:
        raw = self.env.get("SHELL_MEM_LIMIT") or DEFAULT_SHELL_MEM
        try:
            return parse_size(raw)
        except ConfigError:
            raise RunnerError(f"SHELL_MEM_LIMIT: cannot read size {raw!r} (use e.g. 2g)") from None

    def network(self) -> str:
        """The compose network a device shell must be on.

        Its page calls the runner by its compose service name (`runner`),
        which resolves only on the compose network, not on Docker's default
        bridge. Found on the runner's own container (Docker sets a container's
        hostname to its id), so no install-specific network name is written
        down; COUCHDOGS_NETWORK overrides it.
        """
        with self._lock:
            if self._network_name is not None:
                return self._network_name
        name = (self.env.get("COUCHDOGS_NETWORK") or "").strip()
        if not name:
            info = self.docker.inspect(socket.gethostname())
            networks = ((info or {}).get("NetworkSettings") or {}).get("Networks") or {}
            # The compose network is the one that knows this container as
            # `runner` (its service name).
            named = [net for net, cfg in networks.items()
                     if "runner" in ((cfg or {}).get("Aliases") or [])]
            if len(named) == 1:
                name = named[0]
            elif len(networks) == 1:
                name = next(iter(networks))
        if not name:
            raise RunnerError("cannot find the runner's compose network: "
                              "set COUCHDOGS_NETWORK to it")
        with self._lock:
            self._network_name = name
        return name

    def _screen_spec(self, device: str, width: int, height: int, fps: int,
                     title: str | None = None, test: bool = False) -> tuple[str, dict]:
        name = f"couchdogs-screen-{device}"
        labels = {"couchdogs.screen": device, "couchdogs.role": "screen"}
        if title is not None:
            labels[NAME_LABEL] = title
        if test:
            labels[TEST_LABEL] = "1"
        body = {
            "Image": core_image("screen", self.env),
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
            "Labels": labels,
            "HostConfig": {
                # Equal: no swap on top of the cap (shared host).
                "Memory": SCREEN_MEM,
                "MemorySwap": SCREEN_MEM,
                # Xwayland's MIT-SHM needs the clients' IPC namespace (as screen-tv).
                "IpcMode": "host",
                # Gamescope has file capabilities and fails without SYS_NICE.
                "CapAdd": ["SYS_NICE"],
                # The render node for the encoder, and the GPU's primary node:
                # headless Gamescope needs a card node to exist as well. Audio
                # is a null sink inside the screen and no output is used.
                "Devices": [_device(self._render_node()), _device(self._card_node())],
                "Binds": ["/run/udev:/run/udev:ro"],
                "Mounts": self._mounts(device),
                "Init": True,
                # The screen never calls the runner: the default bridge is fine.
                "NetworkMode": "bridge",
            },
        }
        self._with_gpu(body)
        return name, body

    def _shell_spec(self, device: str) -> tuple[str, dict]:
        """The screen's shell: the home screen padd plugs a remote pad into."""
        name = f"couchdogs-{device}-shell"
        mem = self._shell_mem()
        body = {
            "Image": core_image("shell", self.env),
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
                "Mounts": self._mounts(device, tools=True),
                "Init": True,
                # The shell's page calls the runner: it must be on the compose
                # network, where `runner` resolves (not the default bridge).
                "NetworkMode": self.network(),
            },
        }
        self._with_gpu(body)
        return name, body

    def _with_gpu(self, body: dict):
        """On NVIDIA ask the container toolkit for the GPU (ADR 0023); nothing
        otherwise, so AMD and Intel bodies stay as they were."""
        requests = gpu_requests(self.env)
        if requests:
            body["HostConfig"]["DeviceRequests"] = requests

    @staticmethod
    def _mounts(device: str, tools: bool = False) -> list[dict]:
        mounts = [
            volume_mount(SCREENS_VOLUME, "/tmp/.X11-unix", subpath=f"{device}/x11"),
            volume_mount(SCREENS_VOLUME, RUN_DIR, subpath=f"{device}/run"),
        ]
        if tools:
            mounts.append(volume_mount("couchdogs-tools", "/opt/couchdogs-tools", read_only=True))
        return mounts

    def _ensure(self, name: str, body: dict, replace_old: bool = False):
        """Create the container, or start the stopped one, so a restarted
        runner reuses the screen and its volumes (they live outside it).

        One on an older image than its tag is made again when it is stopped,
        or when `replace_old` says it can go while running (the shell: its
        loop and padd attach to a new one). A running screen is never
        replaced: the apps on it would lose their display."""
        info = self.docker.inspect(name)
        running = info is not None and (info.get("State") or {}).get("Running")
        if info is not None and (replace_old or not running) and self._old_image(info, body):
            log(f"{name} runs an older {body['Image']}, making it again")
            if running:
                self.docker.stop(name, 15)
            self.docker.remove(name)
            self.padd.forget(name)
            info = None
        if info is None:
            self.docker.create(name, body)
            self.docker.start(name)
            log(f"started {name}")
        elif not running:
            self.docker.start(name)
            log(f"started {name} again")

    def _old_image(self, info: dict, body: dict) -> bool:
        """The container's image is not the one its tag names now. Unknown
        (no tag here, nothing in the container's record) is not old."""
        image = self.docker.image_inspect(body["Image"])
        have, want = info.get("Image"), (image or {}).get("Id")
        return bool(have and want and have != want)

    def _stop_if_still_idle(self, device: str, deadline: float):
        """The idle stop, under the device's open lock.

        open() takes the same lock, so a reconnect either finishes first (and
        cancels the deadline, so this stop does not run) or waits and then
        starts the screen again instead of getting one that stops underneath.
        """
        with self._open_lock(device):
            with self._lock:
                if self._idle_at.get(device) != deadline or self.clock() < deadline:
                    return  # a launch since: it owns the screen now
                del self._idle_at[device]
                self._left_at.pop(device, None)
            try:
                self._stop(device)
            except DockerError as e:  # one stuck screen must not stop the others
                log(f"{device}: stopping the idle screen failed: {e}")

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
            self._seen.discard(device)
        self._leave(device)
        log(f"{device}: idle screen stopped")

    # --- Readiness and focus ---------------------------------------------

    def _wait_ready(self, device: str) -> bool:
        end = self.clock() + READY_TIMEOUT
        while True:
            if self._ready(device):
                return True
            code = self._exit_code(device)
            if code is not None:
                # The screen container exited (Gamescope aborts without its GPU
                # nodes): polling `docker exec` into a stopped container cannot
                # succeed, so the client gets its 503 at once instead of after
                # READY_TIMEOUT. The exit code is the first thing to look at.
                log(f"{device}: the screen exited with code {code} before it streamed")
                return False
            if self.clock() >= end:
                return False
            self.sleep(POLL)

    def _exit_code(self, device: str) -> int | None:
        """The screen container's exit code once it stopped, or None while it
        still runs (or is not there yet)."""
        info = self.docker.inspect(f"couchdogs-screen-{device}")
        if info is None:
            return None
        state = info.get("State") or {}
        if state.get("Running"):
            return None
        code = state.get("ExitCode")
        return code if code is not None else -1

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
