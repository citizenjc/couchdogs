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
removed (without their volumes, which live outside the containers). The next
launch makes them again.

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

A home also answers who watches it (`watchers`), so a person there can stop one
without walking to the other screen (`unshare`): the stopped watcher goes back
to its own screen exactly as its own Home would, and is told why, since it lost
the picture without pressing anything.

An install with no TV (TV=off in .env, ADR 0032) has no TV screen and no TV
shell, so every TV-only part here is skipped: no TV entry in a home's join
list, no TV picture check, no join to the TV, and the TV's own home answers
"this install has no TV" (404). The household (store, wizard, settings, the
sign-in code) stays here whatever `TV` says: this object holds the household's
runner (`self.tv`), which with a TV is also the TV's screen.
"""
import json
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
from runner import (NAME_LABEL, RUNNING_STATES, TV_SCREEN, Runner, RunnerError,
                    _web_address, _web_port, closing, is_paused, log, tv_on)
from images import core_image
from settings import BUTTON_LABELS, CLOCKS, PICTURE_SIZES, Settings, valid_voice_languages
from spec import PAIR_DIR, PAIR_VOLUME, RUN_DIR, SCREENS_VOLUME, gpu_requests, volume_mount
from viewer import VIEWER_APP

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
# How long a "this screen has a picture" answer is reused: every home poll and
# join asks, and each check is a docker exec.
TV_READY_CACHE = 2.0
# s: a device whose stream asked for its source this recently is streaming. The
# server polls every second while a stream runs (session_manager's
# source_poll), so a restarted runner, which forgot who streams, knows again
# within a second instead of at the next five-minute keepalive, before it
# freezes the app a player has in front of them (ADR 0037).
STREAMING_FRESH = 5.0
# A device's name as the server sends it (the paired client's name): shown on
# the TV as text, kept as a container label.
NAME_MAX = 64
# NAME_LABEL comes from runner.py (the room card names screens too).
TV_NAME = "The TV"
# A screen opened for a test (the server sends "test": true) carries this
# label: no join list shows it and no device can join it (ADR 0025). It is set
# at create like the name, so a reused screen keeps what it was opened as.
TEST_LABEL = "couchdogs.test"
# Where the runner keeps its settings (`DATA_DIR/runner` in compose).
STATE_DIR = "/state"
# A toast is one datagram to the screen's pill daemon (ADR 0033); bounded so a
# forgotten one goes away by itself.
TOAST_SECONDS = 4
# Where each screen's pill daemon binds its socket: beside the screen's
# PipeWire socket, in the run directory the runner already shares for device
# screens (SCREENS_DIR) and mounts for the TV (tv-run, compose.yml).
PILL_SOCKET = "couchdogs-overlay.sock"
TV_RUN_DIR = "/run/couchdogs-tv"
# Typing from the LAN page (ADR 0038): the screen's couchdogs-input socket
# (ADR 0028), beside the pill's. Text goes in pieces the daemon takes whole
# (its MAX_TEXT), as the one sender the page is ("dev" keeps its keys apart
# from a streamed device's). A send waits this long for room in the daemon's
# queue, so a long text is not cut by the kernel's ten-datagram limit.
INPUT_SOCKET = "input.sock"
TYPE_DEV = "web"
TYPE_CHUNK = 32
TYPE_MAX = 500
TYPE_SEND_TIMEOUT = 2.0
# The keys the page offers, as Windows virtual-key codes (the daemon's map).
TYPE_KEYS = {"enter": 0x0D, "backspace": 0x08, "tab": 0x09, "escape": 0x1B,
             "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28}


def screen_run_dir(env: Mapping[str, str], root: Path, screen: str) -> Path:
    """The run directory the runner shares with `screen`'s container.

    The TV's is tv-run (or TV_RUN_DIR), mounted into the runner; a device
    screen's is under SCREENS_DIR. One rule for every socket beside it."""
    return Path(env.get("TV_RUN_DIR") or TV_RUN_DIR) if screen == "tv" else root / screen / "run"


def input_socket(env: Mapping[str, str], root: Path, screen: str) -> Path:
    """The screen's couchdogs-input socket (ADR 0028), beside its pill."""
    return screen_run_dir(env, root, screen) / INPUT_SOCKET


# Settings > Resolution (ADR 0034), in the TV's run directory: the runner
# writes the picked size, the screen writes the size it runs and the TV's modes.
PICTURE_FILE = "picture-size"
TV_SIZE_FILE = "tv-size"
TV_MODES_FILE = "tv-modes"
# The first time an app opens on a screen, its pill says how to get back: once
# per screen, remembered in settings.json (ADR 0033). Short enough to read and
# be gone before the app has drawn its first frame. A streamed device may have
# no pad at all (a laptop), so its hint names the keyboard's Esc too.
HINT_TEXT = "Hold Guide, Back or Esc for Home"
# The TV's own pads go Home with Guide only: a lone Back held is a device pad's
# gesture (padd/router.py), and a lone Esc a streamed keyboard's (the server's
# key_hold), so the TV's hint promises neither.
TV_HINT_TEXT = "Hold Guide for Home"
HINT_SECONDS = 6
# The notice's own bound, as the daemon checks it too.
NOTICE_SECONDS = 60
# The pill's menu on a device's own stream (ADR 0033, 0048, 0049): the same
# bounds the daemon takes in overlay.message. Back is always first; a joined
# device gets Leave, then Close <App> when an app is in front; a touch-only one
# on its own screen gets Home then Close <App>. The format leaves room for four.
MENU_SECONDS = 6
MENU_IDS = ("back", "leave", "close", "home")
MAX_MENU_ITEMS = 4
MAX_MENU_TEXT = 40
CLOSE_PREFIX = "Close "
# The TV's own volume (ADR 0038 part 3): a remote's volume keys move the TV
# screen's default sink, the HDMI sink every TV app and the join viewer play
# into, by this many percent a press. No higher than 100%: past it PipeWire
# amplifies in software and clips.
VOLUME_STEP = 5
VOLUME_CHANGES = ("up", "down", "mute")
VOLUME_SECONDS = 2.0
# pactl talks to the TV screen's pipewire-pulse; like pw-cli (TV_NODE) it needs
# the runtime dir the TV's entry only exports for its own processes.
TV_PACTL = ["env", f"XDG_RUNTIME_DIR={RUN_DIR}", "pactl"]
# padd's count of the host's own inputs (POST /local, ADR 0038 amendment). Older
# than this means padd is down, and then no pad works anyway: zero.
LOCAL_FRESH = 90.0


def clean_name(raw) -> str | None:
    """The name to show, or None: control and format characters removed (a
    newline, a bidi override), stripped, at most NAME_MAX characters."""
    if not isinstance(raw, str):
        return None
    text = "".join(ch for ch in raw if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Cn"))
    return text.strip()[:NAME_MAX].strip() or None


def _title(device: str, labels: dict) -> str:
    return labels.get(NAME_LABEL) or f"Device {device[-4:]}"


# The pad names the one-time hint uses (ADR 0046). "Back" is the position, not
# the printed letter: a PlayStation pad calls it circle and a Switch Pro A.
HINT_WORDS = {
    "xbox": ("Guide", "Back"),
    "playstation": ("PS", "circle"),
    "nintendo": ("Home", "A"),
}


def hint_text(screen: str, family: str = "xbox") -> str:
    """The one-time Controls hint for `screen`: only what its pads and keys do.
    The pad's names follow the family in use (ADR 0046); the Xbox wording is
    the one from before, so a screen with no pad reads the same."""
    home, back = HINT_WORDS.get(family, HINT_WORDS["xbox"])
    if screen == "tv":
        return "Hold " + home + " for Home"
    return "Hold " + home + ", " + back + " or Esc for Home"


def close_text(title: str) -> str:
    """`Close <title>` with the title cut so the whole text stays within the
    daemon's 40 characters. The cut ends with an ellipsis, so a shortened name
    cannot read as a complete one."""
    room = MAX_MENU_TEXT - len(CLOSE_PREFIX)
    if len(title) > room:
        title = title[:room - 1] + "\u2026"
    return CLOSE_PREFIX + title


def _check_target(screen: str):
    """A notice goes to the TV or to a device screen: nothing else, ever."""
    if screen != "tv":
        _check(screen)


def _typing(body) -> list[dict]:
    """The datagrams for one POST /type, or ScreenError: exactly one of a text
    (printable, at most TYPE_MAX characters; a newline is Enter) or a key the
    page offers."""
    if not isinstance(body, dict):
        raise ScreenError('expected {"screen", "text"} or {"screen", "key"}')
    text, key = body.get("text"), body.get("key")
    if (text is None) == (key is None):
        raise ScreenError('send one of "text" or "key"')
    if key is not None:
        vk = TYPE_KEYS.get(key) if isinstance(key, str) else None
        if vk is None:
            raise ScreenError("key is one of " + ", ".join(sorted(TYPE_KEYS)))
        return [{"op": "key", "vk": vk, "down": True, "dev": TYPE_DEV},
                {"op": "key", "vk": vk, "down": False, "dev": TYPE_DEV}]
    if not isinstance(text, str) or not text or len(text) > TYPE_MAX:
        raise ScreenError(f"text is 1 to {TYPE_MAX} characters")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out, run = [], []

    def flush():
        while run:
            piece = "".join(run[:TYPE_CHUNK])
            del run[:TYPE_CHUNK]
            out.append({"op": "text", "text": piece, "dev": TYPE_DEV})

    for ch in text:
        if ch == "\n":
            flush()
            out += [{"op": "key", "vk": TYPE_KEYS["enter"], "down": True, "dev": TYPE_DEV},
                    {"op": "key", "vk": TYPE_KEYS["enter"], "down": False, "dev": TYPE_DEV}]
        elif ch == "\t":
            run.append(" ")
        elif unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Cn"):
            raise ScreenError("text has a character that cannot be typed")
        else:
            run.append(ch)
    flush()
    return out


def _notice(message) -> dict | None:
    """A validated pill notice, or None. The same shape the daemon's own
    validation takes (stack/images/screen/overlay.py): a text of at most 200
    characters, one of the pill's states, and its timing in bounds."""
    if not isinstance(message, dict):
        return None
    op = message.get("op")
    if op in ("cancel", "clear"):
        return {"op": op}
    if op == "badge":
        glyph = message.get("glyph", "ring")
        return {"op": "badge", "glyph": glyph} if glyph in ("ring", "screen", "handheld") else None
    seconds = message.get("seconds")
    if (not isinstance(seconds, (int, float)) or isinstance(seconds, bool)
            or not 0 < float(seconds) <= NOTICE_SECONDS):
        return None
    if op == "toast":
        text = message.get("text")
        if isinstance(text, str) and text.strip():
            return {"op": "toast", "text": text.strip()[:200], "seconds": float(seconds)}
        return None
    if op == "progress":
        label = message.get("label", "Home")
        if not isinstance(label, str) or not label.strip():
            return None
        return {"op": "progress", "label": label.strip()[:40],
                "seconds": min(float(seconds), 10.0)}
    if op == "level":
        label, value = message.get("label"), message.get("value")
        if (not isinstance(label, str) or not label.strip()
                or not isinstance(value, (int, float)) or isinstance(value, bool)):
            return None
        return {"op": "level", "label": label.strip()[:40],
                "value": min(1.0, max(0.0, float(value))), "seconds": float(seconds)}
    if op == "listen":
        label = message.get("label")
        if not isinstance(label, str) or not label.strip():
            return None
        return {"op": "listen", "label": label.strip()[:40], "seconds": float(seconds)}
    if op == "menu":
        # The same rules overlay.message holds: one to four items, each with a
        # known id, its text one to 40 characters, or the daemon drops it.
        items = message.get("items")
        if not isinstance(items, (list, tuple)) or not 0 < len(items) <= MAX_MENU_ITEMS:
            return None
        checked = []
        for item in items:
            if not isinstance(item, dict):
                return None
            item_id, text = item.get("id"), item.get("text")
            if not isinstance(item_id, str) or item_id not in MENU_IDS:
                return None
            if not isinstance(text, str) or not 0 < len(text) <= MAX_MENU_TEXT:
                return None
            checked.append({"id": item_id, "text": text})
        return {"op": "menu", "items": checked, "seconds": float(seconds)}
    return None


def _volume_state(volume_out: str, mute_out: str) -> tuple[int, bool] | None:
    """pactl's `get-sink-volume` and `get-sink-mute` answers as (percent of the
    first channel, muted), or None when either is not what pactl prints."""
    percent = re.search(r"(\d+)%", volume_out)
    mute = re.search(r"Mute:\s*(yes|no)", mute_out)
    if percent is None or mute is None:
        return None
    return int(percent.group(1)), mute.group(1) == "yes"


def _volume_after(change: str, percent: int, muted: bool) -> tuple[int, bool]:
    """Where a volume key leaves the sink: up and down move it a step within
    0..100 and unmute it (a press that changes nothing audible would read as a
    dead remote); mute flips the mute and keeps the level."""
    if change == "mute":
        return percent, not muted
    step = VOLUME_STEP if change == "up" else -VOLUME_STEP
    return min(100, max(0, percent + step)), False


class ScreenError(Exception):
    """A /screens request the caller got wrong: 400."""


class ScreenUnavailable(Exception):
    """A join to a screen that has no picture now (the TV's Gamescope is
    down): 409, the device stays home."""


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
                 clock=time.time, mono=time.monotonic, sleep=time.sleep, spawn=_thread,
                 budget_lock: threading.Lock | None = None, tv: Runner | None = None,
                 settings: Settings | None = None,
                 installer: Installer | None = None, bluetooth=None):
        self.env = env
        self.settings = settings or Settings(Path(env.get("STATE_DIR") or STATE_DIR) / "settings.json")
        self.docker = docker
        self._sweep_leftovers()
        self.padd = padd
        self.clock = clock
        # Freshness runs on a monotonic clock: a forward NTP step at boot must
        # not make a fresh padd count look 90 s old.
        self.mono = mono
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
        self._volume_lock = threading.Lock()
        # padd's count of the host's own pads and keyboards (POST /local, ADR
        # 0038 amendment), and when it said so. Old counts mean padd is down,
        # and no pad works then: they count as zero. Until a first count comes
        # (or LOCAL_FRESH passes), nothing is known and the home stays quiet,
        # so a runner restart never flashes the panel.
        self._started = self.mono()
        self._local_at: float | None = None
        self._local_pads = 0
        self._local_keys = 0
        # Each screen's inputs from the same post (POST /inputs), for its
        # controller indicator: [{"kind", "player", "battery", "charging"}].
        self._inputs: dict[str, list[dict]] = {}
        # The household's Bluetooth, for the TV home's "controller" field.
        self.bluetooth = bluetooth
        self._runners: dict[str, Runner] = {}
        self._opening: dict[str, threading.Lock] = {}
        self._idle_at: dict[str, float] = {}  # device -> stop time
        # device -> when its owner left (release). Not derived from _idle_at:
        # a watched or joined screen's deadline moves while its owner is away.
        self._left_at: dict[str, float] = {}
        # Screens whose idle deadline has been decided: one opened here (its
        # stream owns it) or one found running at start (armed once).
        self._seen: set[str] = set()
        # Devices streaming now: opened and not released. A screen of one that
        # stops by itself is started again (reconcile): Gamescope can crash as
        # the server's capture leaves it for a join (2026-11-20), and a leave
        # then had no screen to come back to.
        self._streaming: set[str] = set()
        # device -> when its stream last asked for its source (STREAMING_FRESH).
        self._sourced: dict[str, float] = {}
        # device -> the name a rename is waiting to put on its screen (ADR 0029):
        # applied when the screen is free (no app, nobody streaming from it).
        self._renames: dict[str, str] = {}
        self._network_name: str | None = None
        # Settings > About, built once: it costs a Docker inspect (ADR 0029).
        self._about_view: dict | None = None
        self._joins: dict[str, str] = {}  # device -> the screen it joined
        # device -> {"screen", "app_id"}: what was in front when its join ring's
        # menu opened. Close stops only that app, even if the front changed
        # while the menu showed. Dropped with the menu, and with the join.
        self._menus: dict[str, dict] = {}
        # "tv" or a device -> (checked at, has a picture)
        self._pictures: dict[str, tuple[float, bool]] = {}
        # The household's runner (ADR 0032): with a TV it is also the TV's
        # screen (it shows a device's screen, tv_join); with none it is only
        # the household's (store, wizard, settings, the installer).
        self.tv = tv
        if tv is not None:
            tv.on_shown = lambda: self.hint("tv")
            tv.notify = lambda text: self.toast("tv", text)
        self.tv_present = tv_on(env)
        # One installer for the whole household: an image belongs to the house,
        # not to a screen, so a device's store sees the TV's queue. The TV's
        # runner has one; a runner without a TV makes its own here.
        self.installer = installer or (tv.installer if tv is not None else Installer(env, docker))
        # A TV join checks the other way first: one at a time, so two at once
        # cannot make a cycle. Device to device needs no such check (a device
        # screen only ever shows its own apps, ADR 0025).
        self._cycle_lock = threading.Lock()
        if tv is not None and self.tv_present:
            tv.join_ok = lambda on: self._join_ok("tv", on)
        if self.tv_present and self.settings.picture_size():
            # The picked size outlives a lost tv-run volume: settings.json is the
            # record, the file is what the screen reads at its next start.
            try:
                self._write_picture(self.settings.picture_size())
            except ScreenNotReady:
                pass  # logged; the screen keeps the file it has

    # --- The API behind /screens -----------------------------------------

    def open(self, device: str, width: int, height: int, fps: int, name=None,
             test: bool = False) -> dict:
        """Start (or reuse) the device's screen and shell; wait until streaming.

        `name` (the paired client's) and `test` (a screen no join list may
        offer, ADR 0025) are kept as the screen's labels at create: a reused
        screen keeps its first ones, except that a renamed device gets its screen
        made again when the screen is free (_rename_screen, ADR 0029)."""
        _check(device)
        title = clean_name(name)
        with self._open_lock(device):
            with self._lock:
                self._seen.add(device)
            # Docker refuses a volume subpath that does not exist.
            (self.root / device / "x11").mkdir(parents=True, exist_ok=True)
            (self.root / device / "run").mkdir(parents=True, exist_ok=True)
            self._rename_screen(device, title)
            body = self._screen_spec(device, width, height, fps, title, test)
            # A running screen on an older image than its tag is made again
            # here when nothing runs on it (this is under the open lock).
            self._refresh_screen(device, *body)
            self._ensure(*body)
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
                self._streaming.add(device)
            # Its device is back: the app it left in front was frozen while
            # nobody saw it, and must run before the stream's first frame and
            # before padd plugs the device's pads into it (ADR 0037).
            self.runner(device).thaw()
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
        if self.tv_present and self._watching() == device and self.runner(device).front() is None:
            self._household_runner().go_home()
            self._send_joins()
            log(f"tv: {device} left, back to the TV's home")
            self.toast("tv", f"{self._display(device)} left")
        info = self.docker.inspect(f"couchdogs-screen-{device}")
        if info is None:
            return {"screen": device}
        with self._lock:
            now = self.clock()
            self._idle_at[device] = now + self.idle_seconds
            self._left_at[device] = now
            self._streaming.discard(device)
            self._sourced.pop(device, None)
        log(f"{device}: released, stopping the screen after {self.idle_seconds / 60:g} min unused")
        return {"screen": device}

    # --- Joining another screen (M6c step 1, ADR 0025) -------------------

    def join(self, device: str, screen: str) -> dict:
        """The device sees and plays on `screen` (the TV or another device's
        screen) until its Home or release."""
        _check(device)
        self._known(device)
        self._open_to_joins(screen)
        if screen == "tv":
            self._no_tv()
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
            # Before the join exists: the server's next source poll shows that
            # screen, and its front must be running by then (ADR 0037). The
            # TV's own front is never frozen.
            self.runner(screen).thaw()
        with self._lock:
            changed = self._joins.get(device) != screen
            self._joins[device] = screen
            # A menu opened on the old join is over.
            had_menu = self._menus.pop(device, None) is not None
        if had_menu:
            self.notify(device, {"op": "clear"})
        log(f"{device}: joined {self._display(screen)}")
        self._send_joins()
        # After the locks are released: the toast is an exec. The joiner never
        # reads its own name: a screen's notices stay out of the picture it
        # shares (ADR 0036). The joiner's own pill says where it is.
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
            # Asked every second while the device streams (STREAMING_FRESH).
            self._sourced[device] = self.clock()
        answer = {"screen": device, "pipewire": f"{SCREENS_DIR}/{device}/run/pipewire-0"}
        if joined == "tv":
            answer = {"screen": "tv", "pipewire": TV_PIPEWIRE}
        elif joined is not None:
            answer = {"screen": joined, "pipewire": f"{SCREENS_DIR}/{joined}/run/pipewire-0"}
        # What is in front of the device's own screen (ADR 0048): the server
        # shows a touch-only device the menu badge only while an app is, since
        # its own Home already takes taps. None (the shell) means no badge.
        answer["front"] = self.runner(device).front()
        return answer

    def home(self, device: str) -> dict:
        """The device shell's page: its apps, and the screens it can join."""
        return self._with_joins(device, self.runner(device).state())

    def launch(self, screen: str, app_id: str, confirm_stop: bool = False, own: bool = False) -> dict:
        """Start an app on `screen` (the TV or a device's). Its one-time
        Controls hint comes later, when the app's window is on screen
        (Runner.on_shown, ADR 0033)."""
        runner = self._household_runner() if screen == "tv" else self.runner(screen)
        return runner.launch(app_id, confirm_stop=confirm_stop, own=own)

    def _pad_family(self, screen: str) -> str:
        """Which face-button family this screen's labels should follow (ADR
        0046): the household's pick, or Automatic's lowest-numbered pad in its
        inputs; Xbox with no pad or an older padd that sends no family."""
        picked = self.settings.button_labels()
        if picked != "auto":
            return picked
        pads = [item for item in self._screen_inputs(screen)
                if item.get("kind") == "pad" and isinstance(item.get("player"), int)]
        if not pads:
            return "xbox"
        family = min(pads, key=lambda item: item["player"]).get("family")
        return family if family in BUTTON_LABELS else "xbox"

    def hint(self, screen: str):
        """The one-time Controls hint on `screen`, once ever (ADR 0033), on its
        own thread like every notice. Never raises: a hint is a courtesy."""
        if screen == "tv" and not self.tv_present:
            return
        try:
            if self.settings.hinted(screen):
                return
            self.settings.set_hinted(screen)  # before the notice: a failure must not repeat it
        except OSError as e:
            log(f"{screen}: cannot remember the controls hint: {e}")
            return
        family = self._pad_family(screen)
        self.spawn(lambda: self.notify(screen, {"op": "toast", "text": hint_text(screen, family),
                                                "seconds": HINT_SECONDS}))

    def go_home(self, device: str) -> dict:
        """Home on the device (Guide, from padd): leave any join, shell in front."""
        _check(device)
        with self._lock:
            screen = self._joins.get(device)
        # Read before the join ends: what is in front there is what the toast
        # names.
        words = self._left_text(device, screen) if screen is not None else None
        self._leave(device)
        result = self._with_joins(device, self.runner(device).go_home())
        if words is not None:
            # The leaver hears it too: a quick Guide goes Home on release with
            # no hold meter, so without this nothing said it left.
            self.toast(device, words)
        return result

    def menu(self, device: str, item: str | None = None) -> dict:
        """The pill's menu on a device's own stream: open it, or carry out the
        item the server sends back.

        Joined, it is the join ring's menu (ADR 0033): Back, Leave, then Close
        the app in front when there is one. On its own screen with an app in
        front and no pad (ADR 0048), it is the touch-only way out: Back, then
        Home, which is the same go_home a Guide press gives and leaves the app
        running, then Close the app. A Home on its own screen needs no menu: the
        shell takes taps.

        The note of what was in front when it opened is why Close stops only
        that app: the front may change while the menu shows, and whatever is in
        front then is never the app a person named. Leave reuses go_home, so
        the join ends, padd hears it, and the leaver gets the same toast a
        Guide press gives.
        """
        _check(device)
        if item is None:
            with self._lock:
                screen = self._joins.get(device)
            if screen is None:
                # Its own screen: the touch menu (ADR 0048). Only while an app
                # is in front, which is the only time the badge shows.
                runner = self.runner(device)
                try:
                    app_id, title = runner.front(), runner.front_title()
                except DockerError as e:
                    log(f"{device}: cannot say what is in front: {e}")
                    app_id, title = None, None
                if app_id is None or app_id == VIEWER_APP:
                    raise ScreenError("nothing is in front of this device's screen")
                items = [{"id": "back", "text": "Back"},
                         {"id": "home", "text": "Home"},
                         {"id": "close", "text": close_text(title or app_id)}]
                with self._lock:
                    self._menus[device] = {"screen": device, "app_id": app_id}
                self.notify(device, {"op": "menu", "items": items, "seconds": MENU_SECONDS})
                return self.home(device)
            app_id, title = None, None
            runner = self._screen_runner(screen)
            if runner is not None:
                try:
                    app_id, title = runner.front(), runner.front_title()
                except DockerError as e:
                    log(f"{device}: cannot say what is in front on {screen}: {e}")
            if app_id == VIEWER_APP:
                # Another device's picture is not this screen's app to close.
                app_id = None
            items = [{"id": "back", "text": "Back"}, {"id": "leave", "text": "Leave"}]
            if app_id is not None:
                items.append({"id": "close", "text": close_text(title or app_id)})
            with self._lock:
                self._menus[device] = {"screen": screen, "app_id": app_id}
            self.notify(device, {"op": "menu", "items": items, "seconds": MENU_SECONDS})
            return self.home(device)
        if item not in ("back", "leave", "close", "home", "dismiss"):
            raise ScreenError('item must be "back", "leave", "close", "home" or "dismiss"')
        with self._lock:
            note = self._menus.pop(device, None)
            joined = self._joins.get(device)
        # Cleared even without a note: a runner restart or a join that ended
        # under the menu drops the note, but the pill still shows its items
        # until it is told otherwise.
        self.notify(device, {"op": "clear"})
        if item == "leave":
            # Leave still means leave when the note is gone (runner restart).
            return self.go_home(device) if joined is not None else self.home(device)
        if item == "home":
            # ADR 0048: exactly a Guide press on the device's own screen, so the
            # app keeps running and only the shell comes back.
            return self.go_home(device)
        if item == "back":
            # ADR 0049: one Escape tap, the remote's Back key, to the screen the
            # menu was opened for. No note (a runner restart) means no screen to
            # tap, so only the clear above happens.
            if note is not None:
                try:
                    self._send_input(note["screen"], _typing({"key": "escape"}))
                except ScreenUnavailable:
                    pass  # already logged by _send_input; Back must not fail
            return self.home(device)
        if note is None:
            return self.home(device)
        if item == "close" and note["app_id"] is not None:
            runner = self._screen_runner(note["screen"])
            if runner is not None:
                try:
                    if note["app_id"] in runner.running():
                        runner.stop(note["app_id"])
                except DockerError as e:
                    log(f"{device}: cannot close {note['app_id']}: {e}")
        return self.home(device)

    def _left_text(self, home: str, screen: str) -> str:
        """The toast a home gets when it leaves `screen` (ADR 0033 amendment):
        "<App> is still running on <screen>" while an app is in front there,
        else "Left <screen>". No card: the Join page row and the home tile's
        "On <screen>" badge carry the rest.

        `home` is a device's own screen id or "tv", for the log. Only an app: a
        screen showing its shell has nothing running, and a TV showing another
        device's picture is not an app. Never raises: a Home must not fail for
        its notice."""
        # Mid-sentence the TV is "the TV" ("Left the TV"), not its title.
        name = "the TV" if screen == "tv" else self._display(screen)
        try:
            runner = self._screen_runner(screen)
            if runner is None:
                return f"Left {name}"
            app_id, title = runner.front(), runner.front_title()
        except DockerError as e:
            log(f"{home}: cannot say what is in front on {screen}: {e}")
            return f"Left {name}"
        if app_id is None or app_id == VIEWER_APP:
            return f"Left {name}"
        return f"{title or app_id} is still running on {name}"

    def _screen_runner(self, screen: str) -> Runner | None:
        """The runner already holding a screen: the TV's (the household's), or a
        device screen's. None when there is none: a screen that stopped has no
        apps left to ask about, and building a runner would ask a gone screen
        for its baselayer."""
        if screen == "tv":
            return self.tv
        with self._lock:
            return self._runners.get(screen)

    def _with_joins(self, device: str, state: dict) -> dict:
        with self._lock:
            joined = self._joins.get(device)
        # "name": this device as the household sees it, for its Settings page
        # (renamed on the TV, ADR 0029). "device": its id, the same one the
        # paired list carries, so Devices can say which of them is this one.
        return {**state, "join": self._device_joins(device), "joined": joined,
                "watchers": self._watchers(device),
                "joinable": self.settings.joinable(device), "settings": self._household(),
                "about": self._about(), "name": self._display(device), "device": device,
                "inputs": self._screen_inputs(device)}

    def _household(self) -> dict:
        """The household values every home carries (ADR 0029): the page groups
        its apps by kind and draws the clock from these."""
        return {"group_by_kind": self.settings.group_by_kind(), "clock": self.settings.clock(),
                "voice_languages": self.settings.voice_languages(),
                "voice_remote": self.settings.voice_remote(),
                "button_labels": self.settings.button_labels()}

    def _about(self) -> dict:
        """Settings > About (ADR 0029), read only: the version this install runs
        and the LAN page's address, when the runner can tell it.

        Built outside the lock: the version is a Docker call, and every join and
        home on other threads waits for this lock. Cached only when Docker
        answered, so one failed inspect does not show "unknown" for the life of
        the runner.
        """
        with self._lock:
            cached = self._about_view
        if cached is not None:
            return cached
        version, revision = self._image_version()
        view = {"version": version or "unknown",
                "web": {"port": _web_port(self.env),
                        "address": _web_address(self.env)}}
        if revision:
            view["revision"] = revision
        if version is not None:
            with self._lock:
                self._about_view = view
        return view

    def _image_version(self) -> tuple[str | None, str | None]:
        """What Settings calls this install's version, and the image's short
        revision when it is a different thing; None for both when Docker cannot
        be asked (the caller then caches nothing).

        A release image says its version (`org.opencontainers.image.version`,
        set by CI's metadata-action, e.g. "1.2.0") and still carries the commit
        it was built from (`...revision`), so About can name both. An image
        built from a clone or by a host rollout shows the commit as its version
        (`...revision`, shortened as git does), with no separate revision line.
        Without either, the tag this install runs ("local" or "latest") is all
        there is. Only a number counts as a version: a manual CI run labels the
        branch name.
        """
        try:
            info = self.docker.image_inspect(core_image("runner", self.env)) or {}
        except DockerError as e:
            log(f"about: {e}")
            return None, None
        labels = (info.get("Config") or {}).get("Labels") or {}
        version = str(labels.get("org.opencontainers.image.version") or "").strip()
        revision = str(labels.get("org.opencontainers.image.revision") or "").strip()
        short = revision[:7] if revision else None
        if re.fullmatch(r"\d+\.\d+\.\d+\S*", version):
            return version, short
        if short:
            return short, None
        return (self.env.get("IMAGE_TAG") or "").strip() or "unknown", None

    def _device_joins(self, device: str) -> list[dict]:
        """The screens this home offers, in one shape: the TV first while it
        has a picture, then every other live device screen with one, by title.
        A test screen is never offered, and never the device's own screen."""
        offered = []
        # Not while the TV shows this device: it would see itself (join refuses).
        # No TV at all (ADR 0032): the home offers only other device screens.
        if (self.tv_present and self.settings.joinable("tv") and self._tv_has_picture()
                and self._watching() != device):
            offered.append({"screen": "tv", "title": TV_NAME,
                            "front_title": self.tv.front_title() if self.tv else None,
                            "away_minutes": None})
        live = [(other, labels) for other, labels in self._live_entries().items()
                if other != device and TEST_LABEL not in labels and self.settings.joinable(other)]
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
        screen's (_ready). False without a TV (ADR 0032): there is no container
        to ask, and nothing may offer a join to it."""
        if not self.tv_present:
            return False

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

    def _household_runner(self) -> Runner:
        """The runner holding the household (ADR 0032): the store, the wizard,
        the sign-in code, the installer. With a TV it is the TV's own runner,
        so a device's home and the TV's talk to the same object; without one
        it is still that runner, only with no screen."""
        if self.tv is None:
            raise RunnerError("this runner has no household")
        return self.tv

    def _no_tv(self):
        """The TV's own paths on an install that has none (ADR 0032).

        A 404, the same answer as for any screen that is not there: the page
        that asks cannot exist, because no TV shell is running.
        """
        if not self.tv_present:
            raise NoSuchScreen("this install has no TV")

    # --- Settings > Resolution (ADR 0034) -------------------------------

    def _tv_run_dir(self) -> Path:
        return Path(self.env.get("TV_RUN_DIR") or TV_RUN_DIR)

    def _picture(self) -> dict:
        """The TV's row: the size its screen runs ("size", None before the
        screen first said) and the sizes it may pick ("sizes", the 1080p,
        1440p and 4K its output lists; none when the output is unknown, so a
        TV is never offered a size it may not show)."""
        run_dir = self._tv_run_dir()
        try:
            size = (run_dir / TV_SIZE_FILE).read_text().strip() or None
        except OSError:
            size = None
        try:
            modes = set((run_dir / TV_MODES_FILE).read_text().split())
        except OSError:
            modes = set()
        return {"size": size, "sizes": [s for s in PICTURE_SIZES if s in modes]}

    def _write_picture(self, size: str) -> None:
        """The picked size where the screen reads it, replaced atomically: a
        screen starting meanwhile reads the old size or the new one."""
        run_dir = self._tv_run_dir()
        tmp = run_dir / f".{PICTURE_FILE}.tmp"
        try:
            tmp.write_text(size + "\n")
            tmp.replace(run_dir / PICTURE_FILE)
        except OSError as e:
            log(f"tv: cannot write the picture size: {e}")
            raise ScreenNotReady(f"cannot save the picture size: {e}") from None

    def set_picture_size(self, size) -> None:
        """Picks the TV's picture size and restarts its screen to take it. A
        size it already runs only records the pick (no restart)."""
        picture = self._picture()
        if size not in picture["sizes"]:
            raise ScreenError("picture_size must be one of the sizes this TV shows: "
                              + (", ".join(picture["sizes"]) or "none known yet"))
        try:
            self.settings.set_picture_size(size)
        except OSError as e:
            raise ScreenNotReady(f"cannot save the setting: {e}") from None
        self._write_picture(size)
        if size == picture["size"]:
            log(f"settings: picture size {size}, the TV already shows it")
            return
        with self._lock:
            self._pictures.pop("tv", None)  # the old Gamescope's node goes with it
        self._household_runner().restart_screen(f"picture size {picture['size']} -> {size}")

    def _homes(self) -> list[str]:
        """Every live home a courtesy reaches: the TV when the install has
        one, then every running device screen."""
        return (["tv"] if self.tv_present else []) + self._live()

    def _watching(self) -> str | None:
        """The device the TV shows, or None (also when Docker does not answer,
        and on an install with no TV)."""
        if self.tv is None or not self.tv_present:
            return None
        try:
            return self.tv.watching()
        except DockerError as e:
            log(f"tv: {e}")
            return None

    def _looked_at(self, device: str) -> bool:
        """Whether somebody sees the device's screen now, so the app in front
        there runs (ADR 0037): its device streaming it (not a screen it
        joined), another device joined to it, or the TV showing it. A device
        streams from open() to release(), or while its stream polls its source
        (a restarted runner forgot the first). The TV's own screen is always
        seen and never asks."""
        with self._lock:
            joined = device in self._joins.values()
            polled = self._sourced.get(device)
            streams = device in self._streaming or (
                polled is not None and self.clock() - polled < STREAMING_FRESH)
            own_stream = streams and device not in self._joins
        return joined or own_stream or self._watching() == device

    def set_local(self, pads: int, keys: int) -> dict:
        """padd's counts of the host's own inputs (POST /local, ADR 0038
        amendment). A fresh count of any means something can drive the TV."""
        with self._lock:
            self._local_at = self.mono()
            self._local_pads, self._local_keys = pads, keys
        return {}

    def set_inputs(self, pads: int, keys: int, screens: dict[str, list[dict]]) -> dict:
        """padd's POST /inputs: the host's counts (as set_local) and which
        inputs play on each screen now."""
        self.set_local(pads, keys)
        with self._lock:
            self._inputs = screens
        return {}

    def _screen_inputs(self, screen: str) -> list[dict]:
        """The inputs playing on `screen`, or none when padd's last post is
        stale (padd down: no pad works then). A pad whose kernel driver gives
        no battery takes BlueZ's (Battery1) by its address; the address never
        reaches a page (home polish 4)."""
        with self._lock:
            at = self._local_at
            if at is None or self.mono() - at > LOCAL_FRESH:
                return []
            items = list(self._inputs.get(screen, []))
        batteries = {}
        if self.bluetooth is not None and any("address" in item for item in items):
            batteries = self.bluetooth.batteries()
        out = []
        for item in items:
            item = dict(item)
            address = item.pop("address", None)
            if item.get("battery") is None and address in batteries:
                item["battery"] = batteries[address]
            out.append(item)
        return out

    def _local_inputs(self) -> int | None:
        """pads + keys from a fresh count, 0 from a stale one, or None while no
        count has arrived yet and the runner is still young."""
        with self._lock:
            at = self._local_at
            if at is None:
                return None if self.mono() - self._started < LOCAL_FRESH else 0
            fresh = self.mono() - at <= LOCAL_FRESH
            return self._local_pads + self._local_keys if fresh else 0

    def _controller(self, local: int | None) -> dict | None:
        """The TV home's "controller" (ADR 0038 amendment): null while anything
        on the host can drive it, or while it is too early to know; else what
        auto-pair is doing about it."""
        if local is None or local > 0:
            return None
        if self.bluetooth is None:
            return {"state": "off", "name": None}
        have, state, name = self.bluetooth.controller_state()
        return None if have else {"state": state, "name": name}

    def tv_home(self) -> dict:
        """The TV shell's page: its apps, and the device screens it can show."""
        self._no_tv()
        tv = self._household_runner()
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
            if not self.settings.joinable(device):
                continue  # its owner turned joins off (ADR 0027)
            if self._has_picture(device, lambda d=device: self._ready(d)):
                offered.append({"screen": device, "title": _title(device, labels),
                                "front_title": self.runner(device).front_title(),
                                "away_minutes": self._away_minutes(device)})
        # "tv": the page's TV-only Settings rows key on it.
        # "controller": what to say when nothing can drive the TV (ADR 0038
        # amendment). Only the TV's home: a device brings its own input.
        return {**state, "join": offered, "joined": self._watching(),
                "watchers": self._watchers("tv"),
                "joinable": self.settings.joinable("tv"), "tv": True,
                "controller": self._controller(self._local_inputs()),
                "inputs": self._screen_inputs("tv"),
                "picture": self._picture(),
                "settings": self._household(), "about": self._about()}

    def tv_join(self, device: str) -> dict:
        """The TV shows the device's screen, its pads play there, until TV Home."""
        self._no_tv()
        _check(device)
        self._known(device)
        tv = self._household_runner()
        with self._cycle_lock:
            with self._lock:
                joined = self._joins.get(device)
            if joined == "tv":
                raise ScreenUnavailable("this device has joined the TV: it shows the TV now")
            if TEST_LABEL in (self._live_entries().get(device) or {}):
                raise ScreenError("a test screen cannot be joined")
            self._open_to_joins(device)
            if not self._has_picture(device, lambda: self._ready(device)):
                raise ScreenUnavailable("that screen has no picture now")
            # Before the viewer starts: the TV's first frame of that screen is
            # a live one, and the TV's pads go to a running front (ADR 0037).
            self.runner(device).thaw()
            tv.watch(device, self._display(device))
        log(f"tv: showing {device}")
        self._send_joins()
        # The device's notice stays out of the picture the TV shows (ADR 0036).
        self.toast(device, f"{TV_NAME} joined")
        return self.tv_home()

    def tv_go_home(self) -> dict:
        """Home on the TV (Guide on a TV pad, the page's Back): ends watching."""
        self._no_tv()
        watched = self._watching()
        # The same toast a device's own Home gives (ADR 0033 amendment: every
        # home is equal), read before the viewer goes.
        words = self._left_text("tv", watched) if watched is not None else None
        self._tv_back_home(toast=True)
        if words is not None:
            self.toast("tv", words)
        return self.tv_home()

    def _tv_back_home(self, toast: bool):
        """The TV back to its own home: the viewer gone, its pads back, and the
        device it showed told it left when `toast` (a TV Home press). A device
        that stopped sharing says so on the TV itself instead: the person who
        did it pressed the button, and the TV is the one that lost its picture."""
        watched = self._watching()
        self._household_runner().go_home()
        self._send_joins()
        if watched is not None and toast:
            self.toast(watched, f"{TV_NAME} left")

    def _leave(self, device: str):
        left = self._drop_join(device)
        if left is not None:
            self.toast(left, f"{self._display(device)} left")

    def _drop_join(self, device: str, only: str | None = None) -> str | None:
        """End the device's join and tell padd (its pads go back). Returns the
        screen it left, or None. `only`: end it only while it is still that
        screen's, so a stop sharing cannot end a join made since."""
        with self._lock:
            left = self._joins.get(device)
            if left is None or (only is not None and left != only):
                return None
            del self._joins[device]
            had_menu = self._menus.pop(device, None) is not None
        if had_menu:
            self.notify(device, {"op": "clear"})
        log(f"{device}: left {self._display(left)}")
        self._send_joins()
        return left

    def _drop_stopped_joins(self, live: list[str]):
        """A join to a device screen that stopped is over: there is no picture
        to show, its pads would play in a container that is gone, and the
        owner is back on its own screen. No toast: the screen it would go to
        is the one that stopped."""
        with self._lock:
            gone = [(d, s) for d, s in self._joins.items() if s != "tv" and s not in live]
        for device, _ in gone:
            # Back on its own screen at the next source poll: the app it left in
            # front there runs first (ADR 0037).
            self._thaw(device)
        with self._lock:
            gone = [(d, s) for d, s in gone if self._joins.get(d) == s]
            menus = []
            for device, _ in gone:
                del self._joins[device]
                if self._menus.pop(device, None) is not None:
                    menus.append(device)
        for device in menus:
            self.notify(device, {"op": "clear"})
        for device, target in gone:
            log(f"{device}: {target}'s screen stopped, back home")
        if gone:
            self._send_joins()

    def _thaw(self, device: str):
        """thaw() on a device screen's runner if it has one: a screen stopped
        meanwhile has nothing to thaw, and building a runner for it would ask
        its screen for a baselayer."""
        with self._lock:
            runner = self._runners.get(device)
        if runner is not None:
            runner.thaw()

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
            if frm == on or not self.settings.joinable(on):
                return False
            if on == "tv":  # only a device joins the TV, and only with one there
                return frm != "tv" and self.tv_present and self._watching() != frm and self._tv_has_picture()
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
                        installer=self.installer,
                        input_socket=input_socket(self.env, self.root, device))
        runner.join_ok = lambda on, d=device: self._join_ok(d, on)
        runner.on_shown = lambda d=device: self.hint(d)
        runner.notify = lambda text, d=device: self.toast(d, text)
        runner.someone_looks = lambda d=device: self._looked_at(d)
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
        return self._household_runner().store()

    def household(self, device: str) -> Runner:
        """The runner holding the household, asked from `device`'s shell.

        Like the store, the device is checked but needs no open screen: the
        household (the sign-in code, first-run wizard) is one for every home, so
        a household with no TV meets the wizard on the first device that connects.
        """
        _check(device)
        return self._household_runner()

    def signout(self, device: str | None = None) -> dict:
        """Sign out every browser (ADR 0031), from a screen or the LAN page.

        A new signing secret ends every session at once, so every other live
        home is told why it has to sign in again, the way a household setting's
        change is (ADR 0029). `device` is "tv" for the TV's own shell and None
        for the LAN page, which is no screen.
        """
        if device not in (None, "tv"):
            _check(device)
        self._household_runner().household_signout()
        text = (f"{self._display(device)} signed out every browser" if device
                else "The Couchdogs page signed out every browser")
        for other in self._homes():
            if other != device:
                self.toast(other, text)
        return {}

    def install(self, device: str, app_id: str) -> dict:
        _check(device)
        log(f"{device}: installing {app_id}")
        return self._household_runner().install(app_id)

    def remove_app(self, device: str, app_id: str) -> dict:
        _check(device)
        log(f"{device}: removing {app_id}")
        return self._household_runner().remove_app(app_id)

    # --- Who may join, names and toasts ---------------------------------

    def _open_to_joins(self, screen):
        """409 for a screen whose home turned "Others can join this screen" off
        (ADR 0027). Any other refusal is the join's own check."""
        if isinstance(screen, str) and not self.settings.joinable(screen):
            raise ScreenUnavailable("that screen does not take joins")

    def set_joinable(self, screen: str, on) -> dict:
        """The home of `screen` ("tv" or a device) turns joins on or off. Off
        also ends the joins already there: the devices go back to their own
        screens and the TV, if it shows the screen, to its home."""
        if screen != "tv":
            _check(screen)
        else:
            self._no_tv()
        try:
            self.settings.set_joinable(screen, on)
        except ValueError as e:
            raise ScreenError(str(e)) from None
        except OSError as e:
            raise ScreenNotReady(f"cannot save the setting: {e}") from None
        log(f"{screen}: others can join: {'yes' if on else 'no'}")
        if not on:
            with self._lock:
                gone = [d for d, s in self._joins.items() if s == screen]
                menus = []
                for device in gone:
                    del self._joins[device]
                    if self._menus.pop(device, None) is not None:
                        menus.append(device)
            for device in menus:
                self.notify(device, {"op": "clear"})
            for device in gone:
                log(f"{device}: {self._display(screen)} closed to joins, back home")
            if screen != "tv" and self._watching() == screen:
                self._household_runner().go_home()
                log(f"tv: {screen} closed to joins, back to the TV's home")
                gone.append("tv")
            if gone:
                self._send_joins()
        return self.tv_home() if screen == "tv" else self.home(screen)

    def set_settings(self, screen: str, body: dict) -> dict:
        """POST /settings on one screen's home (ADR 0029).

        "joinable" is that screen's own (ADR 0027). "group_by_kind", "clock",
        "voice_languages" and "button_labels" are the household's and any home
        sets them (ADR 0029 as amended): a paired device is the household's too.
        A change is toasted on every other home, so each sees why it changed.
        Answers that screen's home, so the page redraws from the runner.
        """
        if screen != "tv":
            _check(screen)
        else:
            self._no_tv()
        keys = [key for key in ("joinable", "group_by_kind", "clock", "voice_languages",
                                "button_labels", "picture_size") if key in body]
        if not keys:
            raise ScreenError('expected {"joinable": true|false}, {"group_by_kind": true|false}, '
                              '{"clock": "24h"|"12h"}, {"voice_languages": [...]}, '
                              '{"button_labels": "auto"|"xbox"|"playstation"|"nintendo"} or '
                              '{"picture_size": "1920x1080"}')
        if "picture_size" in body:
            # The TV's own, alone: it restarts the TV's screen, which nothing
            # else in the same body should ride on. A device's size is its
            # client's (Moonlight's own setting).
            if screen != "tv":
                raise ScreenError("only the TV has a picture size; a device's comes from its client")
            if len(keys) > 1:
                raise ScreenError("picture_size goes alone")
            self.set_picture_size(body["picture_size"])
            return self.tv_home()
        household = [key for key in ("group_by_kind", "clock", "voice_languages",
                                     "button_labels") if key in body]
        # Every value is checked before anything is written: a body that is wrong
        # in one place must change nothing, or the page and the file disagree
        # (the shell checks too; the runner is the one that has to hold).
        if "joinable" in body and not isinstance(body["joinable"], bool):
            raise ScreenError("joinable must be true or false")
        if "group_by_kind" in body and not isinstance(body["group_by_kind"], bool):
            raise ScreenError("group_by_kind must be true or false")
        if "clock" in body and body["clock"] not in CLOCKS:
            raise ScreenError(f"clock must be {CLOCKS[0]!r} or {CLOCKS[1]!r}")
        if "voice_languages" in body and valid_voice_languages(body["voice_languages"]) is None:
            raise ScreenError("voice_languages must be up to 5 different codes from the list")
        if "button_labels" in body and body["button_labels"] not in BUTTON_LABELS:
            raise ScreenError("button_labels must be " + ", ".join(BUTTON_LABELS))
        if "joinable" in body:
            self.set_joinable(screen, body["joinable"])
        if household:
            before = (self.settings.group_by_kind(), self.settings.clock(),
                      tuple(self.settings.voice_languages()), self.settings.button_labels())
            try:
                if "group_by_kind" in body:
                    self.settings.set_group_by_kind(body["group_by_kind"])
                if "clock" in body:
                    self.settings.set_clock(body["clock"])
                if "voice_languages" in body:
                    self.settings.set_voice_languages(body["voice_languages"])
                if "button_labels" in body:
                    self.settings.set_button_labels(body["button_labels"])
            except ValueError as e:  # the setters' own check, kept as a backstop
                raise ScreenError(str(e)) from None
            except OSError as e:
                raise ScreenNotReady(f"cannot save the setting: {e}") from None
            log(f"settings: group by kind {'on' if self.settings.group_by_kind() else 'off'}, "
                f"clock {self.settings.clock()}, "
                f"{len(self.settings.voice_languages())} voice language(s)")
            said = []
            if self.settings.group_by_kind() != before[0]:
                said.append("grouped apps by kind" if before[0] is False else "stopped grouping apps")
            if self.settings.clock() != before[1]:
                said.append("set the clock to " + ("12-hour" if self.settings.clock() == "12h" else "24-hour"))
            if tuple(self.settings.voice_languages()) != before[2]:
                said.append("set the voice languages")
            if self.settings.button_labels() != before[3]:
                said.append("changed the button labels")
            if said:
                # Every other home hears of it, not only the TV: all homes are
                # equal, and a household may have no TV at all.
                text = f"{self._display(screen)} {' and '.join(said)}"
                for other in self._homes():
                    if other != screen:
                        self.toast(other, text)
        return self.tv_home() if screen == "tv" else self.home(screen)

    def unshare(self, screen: str, who) -> dict:
        """Stop `who` watching `screen`, from that screen's own home (M6c).

        A watcher can always go Home on its own screen, but nobody wants to walk
        to the other device to stop it. The watcher leaves exactly as its own
        Home would leave: its pads go back (padd's map) and the server's next
        source poll turns its stream back to its own screen. It is told, because
        it lost the picture without pressing anything. A watcher that already
        left is not an error: a double press must be harmless, and answers this
        screen's home unchanged.
        """
        if screen == "tv":
            self._no_tv()
        else:
            _check(screen)
            self._known(screen)
        if not isinstance(who, str) or (who != "tv" and not DEVICE_RE.fullmatch(who)):
            raise ScreenError(f"unknown screen: {who!r}")
        if who == "tv":
            # Only while it really shows this screen: the TV may be on its home
            # or on another device, and then nothing here may move it. The
            # check and the Home under the cycle lock, as tv_join holds it
            # across its watch: a TV Join between them would be undone.
            with self._cycle_lock:
                stopped = screen != "tv" and self._watching() == screen
                if stopped:
                    self._tv_back_home(toast=False)
        else:
            with self._lock:
                watching = self._joins.get(who) == screen
            if watching:
                # Its stream turns back to its own screen at the next source
                # poll: the app it left in front there runs first (ADR 0037).
                self._thaw(who)
            stopped = self._drop_join(who, only=screen) is not None
        if stopped:
            log(f"{screen}: stopped sharing with {who}")
            self.toast(who, f"{self._display(screen)} stopped sharing")
        return self.tv_home() if screen == "tv" else self.home(screen)

    def _watchers(self, screen: str) -> list[dict]:
        """Who watches `screen`: every device joined to it, and the TV while it
        shows it, the TV first and then by title.

        A test screen is never listed, as it is never offered: a screen opened
        for a test must not sit on any home in the house (ADR 0025). A device
        whose own screen stopped cannot be streaming anywhere, so it is left
        out until the next pass drops its join.
        """
        with self._lock:
            joined = [device for device, target in self._joins.items() if target == screen]
        tv_watches = screen != "tv" and self._watching() == screen
        if not joined and not tv_watches:
            return []  # nobody watches: no Docker call, and nothing on the page
        live = self._live_entries()
        watched = []
        for device in joined:
            labels = live.get(device)
            if labels is None or TEST_LABEL in labels:
                continue
            watched.append({"screen": device, "title": _title(device, labels)})
        watched.sort(key=lambda entry: (entry["title"].lower(), entry["screen"]))
        if tv_watches:
            # The TV is the household's; a device watching is one person's.
            watched.insert(0, {"screen": "tv", "title": TV_NAME})
        return watched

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
        thread (as the idle stops): a screen that does not take the datagram must
        not hold up a join, a leave or the 1 s pass. Never raises: a toast is a
        courtesy, and the join or leave it announces has already happened. A
        toast to the TV on an install with none (ADR 0032) is dropped."""
        if screen == "tv" and not self.tv_present:
            return
        self.spawn(lambda: self.notify(screen, {"op": "toast", "text": text,
                                                "seconds": TOAST_SECONDS}))

    # --- The one notify API (ADR 0033) -----------------------------------

    def pill_socket(self, screen: str) -> Path:
        """The pill daemon's socket for `screen`: in the run directory the runner
        shares with that screen's container (SCREENS_DIR for a device screen,
        tv-run for the TV)."""
        return screen_run_dir(self.env, self.root, screen) / PILL_SOCKET

    def notify(self, screen: str, message: dict) -> bool:
        """Draw one notice on `screen` (its own output only, never the picture
        it shares, ADR 0036): the one path for every notice a screen shows
        (ADR 0033). `message` is a pill
        state - toast, badge, progress, level, listen, pick, menu, cancel or clear - and it is
        checked here, because the daemon is another image and a bad datagram
        would only be logged there. Never raises: a notice is a courtesy, and
        what it announces has already happened. True when the daemon took it."""
        try:
            _check_target(screen)
        except ScreenError:
            log(f"not a screen to notify: {screen!r}")
            return False
        if screen == "tv" and not self.tv_present:
            return False  # no TV (ADR 0032): nothing to draw on, not a failure
        clean = _notice(message)
        if clean is None:
            log(f"{screen}: not a notice, dropped: {message!r}"[:200])
            return False
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            # Never wait: a hung daemon's full queue is a lost notice, not a
            # runner thread (or padd's hold worker) stuck behind it.
            sock.setblocking(False)
            try:
                sock.sendto(json.dumps(clean).encode("utf-8"), str(self.pill_socket(screen)))
            finally:
                sock.close()
            return True
        except OSError as e:
            # No daemon (an older image, or it is restarting) is one lost notice,
            # never an error a caller has to handle.
            log(f"{screen}: no pill on {self.pill_socket(screen)}: {e}")
            return False

    # --- Typing from the LAN page (ADR 0038) ------------------------------

    def typing_screens(self) -> dict:
        """The screens the LAN page can type into: the TV (when there is one)
        and every open device screen, test screens never (ADR 0025)."""
        screens = []
        for device, labels in self._live_entries().items():
            if TEST_LABEL not in labels:
                screens.append({"screen": device, "title": _title(device, labels)})
        screens.sort(key=lambda entry: (entry["title"].lower(), entry["screen"]))
        if self.tv_present:
            screens.insert(0, {"screen": "tv", "title": TV_NAME})
        return {"screens": screens}

    def type_into(self, screen: str, body: dict) -> dict:
        """POST /type {screen, text} or {screen, key}: text or one key press into
        the app in front on that screen, through its couchdogs-input socket."""
        datagrams = _typing(body)
        if screen != "tv":
            _check(screen)
            labels = self._live_entries().get(screen)
            if labels is None or TEST_LABEL in labels:
                raise NoSuchScreen("that screen is not open")
        elif not self.tv_present:
            raise NoSuchScreen("this install has no TV")
        return {"sent": self._send_input(screen, datagrams)}

    def _send_input(self, screen: str, datagrams: list[dict]) -> int:
        """Sends the datagrams to `screen`'s couchdogs-input socket and answers
        how many. Shared by typing and the menu's Back, so both take the same
        path and dev name."""
        path = str(input_socket(self.env, self.root, screen))
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        sock.settimeout(TYPE_SEND_TIMEOUT)
        try:
            for datagram in datagrams:
                sock.sendto(json.dumps(datagram).encode("utf-8"), path)
        except OSError as e:
            # Never the text: only that this screen took none (or not all).
            log(f"{screen}: typing not delivered: {e.__class__.__name__}")
            raise ScreenUnavailable("that screen is not taking typing right now") from None
        finally:
            sock.close()
        return len(datagrams)

    def volume(self, change) -> dict:
        """POST /volume {change: up|down|mute}: the TV's own volume, from a
        remote's volume keys (ADR 0038 part 3), shown in the TV's pill. Only
        the TV: a device's sound plays on the device, which has its own keys.
        Serialized, so a held key's repeats never read a level another press
        is still writing."""
        if change not in VOLUME_CHANGES:
            raise ScreenError('expected {"change": "up" | "down" | "mute"}')
        if not self.tv_present:
            raise NoSuchScreen("this install has no TV")

        def pactl(*args) -> str:
            try:
                code, out = self.docker.exec(TV_SCREEN, [*TV_PACTL, *args], timeout=5)
            except DockerError as e:
                log(f"tv volume: {e}")
                raise ScreenUnavailable("the TV's sound is not up right now") from None
            if code != 0:
                log(f"tv volume: pactl {args[0]} exited {code}: {out.strip()[:200]}")
                raise ScreenUnavailable("the TV's sound is not up right now")
            return out

        with self._volume_lock:
            state = _volume_state(pactl("get-sink-volume", "@DEFAULT_SINK@"),
                                  pactl("get-sink-mute", "@DEFAULT_SINK@"))
            if state is None:
                log("tv volume: pactl gave no volume for the default sink")
                raise ScreenUnavailable("the TV's sound is not up right now")
            percent, muted = _volume_after(change, *state)
            if percent != state[0]:
                pactl("set-sink-volume", "@DEFAULT_SINK@", f"{percent}%")
            if muted != state[1]:
                pactl("set-sink-mute", "@DEFAULT_SINK@", "1" if muted else "0")
        self.notify("tv", {"op": "level", "label": "Muted" if muted else "Volume",
                           "value": 0.0 if muted else percent / 100,
                           "seconds": VOLUME_SECONDS})
        return {"volume": percent, "muted": muted}

    # --- The 1 s loop ----------------------------------------------------

    def reconcile(self):
        """Arms idle timers for screens found running, stops the due ones, and
        gives every live device screen its pass (front gone, baselayer, tags).

        The TV never calls this on its own tick (api.screens_forever does): an
        idle stop waits up to 15 s per container, and the TV's pass is what
        brings the shell back and keeps padd's front fresh.
        """
        live = self._live()
        self._revive(live)
        self._drop_stopped_joins(live)
        now = self.clock()
        watched = self._watching()
        if watched is not None and watched not in live:
            # The viewer keeps running when the screen's PipeWire goes away,
            # so this is what brings the TV home.
            log(f"tv: {watched}'s screen stopped, back to the TV's home")
            try:
                self._household_runner().go_home()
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

    def _revive(self, live: list[str]):
        """Start again the screen of a device still streaming whose screen
        stopped by itself (Gamescope crashed). Its apps are gone with it, but the
        device gets its home back, and a leave from a join has somewhere to go:
        the server keeps asking for the device's own screen and switches once it
        answers. A join to a stopped screen is not dropped here: the device that
        joined it is what matters, and _drop_stopped_joins handles the others."""
        with self._lock:
            dead = [d for d in self._streaming if d not in live]
        for device in dead:
            lock = self._open_lock(device)
            if not lock.acquire(blocking=False):
                continue  # an open is starting it now (it may wait for Gamescope)
            try:
                with self._lock:
                    if device not in self._streaming:
                        continue  # released meanwhile
                for name in (f"couchdogs-screen-{device}", f"couchdogs-{device}-shell"):
                    info = self.docker.inspect(name)
                    if info is None or (info.get("State") or {}).get("Running"):
                        continue
                    try:
                        self.docker.start(name)
                        log(f"{device}: {name} stopped under a stream, started it again")
                    except DockerError as e:
                        log(f"{device}: starting {name} again failed: {e}")
                with self._lock:
                    self._runners.pop(device, None)  # its apps went with the screen
            finally:
                lock.release()

    def _live(self) -> list[str]:
        """Device screens whose screen container runs (found in Docker, so a
        runner restart picks them up again)."""
        return list(self._live_entries())

    def _sweep_leftovers(self):
        """Remove exited device screen/shell containers left by an earlier run.

        Only exact device-screen names (never the TV's compose containers or
        app containers) and never a running or paused one, so a live screen is
        untouched. Containers left by a crash, a failed start or an old runner
        that kept stopped screens would otherwise pile up for ever.
        """
        try:
            entries = self.docker.list({})
        except DockerError as e:
            log(f"screen cleanup skipped: {e}")
            return
        for entry in entries:
            if entry.get("State") in RUNNING_STATES:
                continue
            name = _name(entry)
            device = None
            if name.startswith("couchdogs-screen-"):
                device = name.removeprefix("couchdogs-screen-")
            elif name.startswith("couchdogs-") and name.endswith("-shell"):
                device = name[len("couchdogs-"):-len("-shell")]
            if not device or not DEVICE_RE.fullmatch(device):
                continue
            labels = entry.get("Labels") or {}
            if labels.get("couchdogs.role") not in ("screen", "shell"):
                continue
            try:
                self.docker.remove(name)
                log(f"removed leftover {name}")
            except DockerError as e:
                log(f"could not remove leftover {name}: {e}")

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
                # Xwayland's MIT-SHM needs the client's IPC namespace (as the screen).
                "IpcMode": "host",
                "Devices": [_device(self._render_node())],
                # Pad nodes padd creates inside (mknod).
                "DeviceCgroupRules": ["c 13:* rmw"],
                # padd's fake-udev sends the "add" uevent on the shell's own
                # netlink socket (compose's `shell` gets this too).
                "CapAdd": ["NET_ADMIN"],
                "Tmpfs": {"/run/udev": "mode=755"},
                # The pair socket too, like compose's TV shell: a household may
                # have no TV, so any home can enter a PIN or forget a device.
                "Mounts": self._mounts(device, tools=True)
                + [volume_mount(PAIR_VOLUME, PAIR_DIR)],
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

    def _rename_screen(self, device: str, title: str | None) -> None:
        """Make the screen again when the device's name changed (ADR 0029).

        The name is a container label, and Docker cannot change a label after
        create, so a renamed device would keep the old name until its screen was
        made for another image. The rename lands at the device's next connect
        where the screen is free, and only there: free means the screen is not
        running (a stopped screen has no stream to end, and an idle stop leaves
        it stopped) or its owner had left (`release` sets `_left_at`, read here
        before open() pops it) and nobody else watches it (a device joined to
        it, or the TV showing it), and no app runs on it. Never while an app runs
        there (that screen would lose its display) and never while its owner
        still has a stream on it (the server's five-minute keepalive also posts
        /screens, and recreating the screen under a live stream is a black
        picture, a restarted shell and a TV joined to it sent home).

        `_idle_at` cannot say "the owner is away": reconcile arms it for every
        running screen a restarted runner finds, a live stream's included. A
        rename put off this way is remembered (`_renames`) and applied by a
        later connect or keepalive once the screen is free, so it never needs a
        second trip to the TV. Its volume (x11, run) lives outside the
        containers, so nothing is lost.
        """
        if not title:
            return  # the server sent no name: the screen keeps what it has
        name = f"couchdogs-screen-{device}"
        info = self.docker.inspect(name)
        if info is None:
            with self._lock:
                self._renames.pop(device, None)
            return
        labels = (info.get("Config") or {}).get("Labels") or {}
        if labels.get(NAME_LABEL) == title:
            with self._lock:
                self._renames.pop(device, None)  # the new name is on the screen
            return
        running = bool((info.get("State") or {}).get("Running"))
        running_app = any(entry.get("State") in RUNNING_STATES
                          and "couchdogs.app" in (entry.get("Labels") or {})
                          for entry in self.docker.list({"couchdogs.screen": device}))
        # Outside the lock: it asks Docker. A screen the TV shows is watched even
        # after its owner left (N4).
        tv_watching = running and self._watching() == device
        with self._lock:
            logged_before = self._renames.get(device) == title
            self._renames[device] = title
            # Not `_idle_at`: reconcile arms that for every running screen a
            # restarted runner finds, so it cannot tell "the owner is away"
            # from "found at start" and a keepalive would recreate the screen
            # under a live stream (N2). Read before open() pops it.
            in_use = running and device not in self._left_at
            # Another device joined to it, or the TV showing it: recreating the
            # screen would send them home, so the rename waits for them too (N4).
            watched = tv_watching or (running and device in self._joins.values())
        if running_app or in_use or watched:
            if logged_before:
                return
            # Once per (screen, wanted name): a keepalive every five minutes must
            # not write this line for ever.
            if running_app:
                log(f"{device}: renamed while an app runs on it: its screen keeps the old "
                    f"name ({labels.get(NAME_LABEL, 'none')}) until the app closes and the screen stops")
            elif in_use:
                log(f"{device}: renamed while it streams: its screen keeps the old name "
                    f"({labels.get(NAME_LABEL, 'none')}) until the device leaves")
            else:
                log(f"{device}: renamed while others watch its screen: it keeps the old name "
                    f"({labels.get(NAME_LABEL, 'none')}) until they leave")
            return
        self._recreate_screen(device, name, title)

    def _recreate_screen(self, device: str, name: str, title: str) -> None:
        """The screen and its shell made again from scratch, with `title` as the
        label. Called only when nothing runs on it and nobody streams from it."""
        log(f"{device}: now named {title}, making its screen again")
        for old in (f"couchdogs-{device}-shell", name):
            if self.docker.inspect(old) is not None:
                self.docker.stop(old, 15)
                self.docker.remove(old)
                self.padd.forget(old)
        with self._lock:
            self._runners.pop(device, None)
            self._renames.pop(device, None)

    def _refresh_screen(self, device: str, name: str, body: dict) -> None:
        """Make a running screen and its shell again when the screen runs an
        older image than its tag, no app does, its owner had left and nobody
        else watches it.

        `_ensure` keeps a running screen, because the apps on it would lose
        their display; a screen nobody plays on has only its home to lose, and
        the device is opening it now. Without this a device that reconnects
        before the idle stop kept an old Gamescope and an old overlay for
        hours, and its hold pill drew with the old styling (owner, 2026-11-21).
        With an app running, today's behaviour: it stays until it stops.

        Stopped and removed, not restarted: `_ensure` then makes both fresh, so
        they are the image its tag names. Called under the device's open lock.
        """
        info = self.docker.inspect(name)
        if info is None or not (info.get("State") or {}).get("Running"):
            return  # nothing to keep: _ensure makes or starts it
        if not self._old_image(info, body):
            return
        if any(entry.get("State") == "running" and "couchdogs.app" in (entry.get("Labels") or {})
               for entry in self.docker.list({"couchdogs.screen": device})):
            log(f"{device}: {name} runs an older {body['Image']}, but an app runs on it: kept")
            return
        # The rename's rule for "free" (_rename_screen): the server's keepalive
        # also posts /screens, so a device still streaming its home must keep
        # it, and so must a device joined to it or the TV showing it. Read
        # before open() pops `_left_at`.
        tv_watching = self._watching() == device
        with self._lock:
            in_use = device not in self._left_at
            watched = tv_watching or device in self._joins.values()
        if in_use or watched:
            return
        log(f"{device}: {name} runs an older {body['Image']}, making it and its shell again")
        for old in (f"couchdogs-{device}-shell", name):
            if self.docker.inspect(old) is not None:
                self.docker.stop(old, 15)
                self.docker.remove(old)
                self.padd.forget(old)
        with self._lock:
            self._runners.pop(device, None)  # its front was read from the old one

    def _ensure(self, name: str, body: dict, replace_old: bool = False):
        """Create the container, or start the stopped one, so a restarted
        runner reuses the screen and its volumes (they live outside it).

        One on an older image than its tag is made again when it is stopped,
        or when `replace_old` says it can go while running (the shell: its
        loop and padd attach to a new one). A running screen is never replaced
        here: the apps on it would lose their display (`_refresh_screen` is the
        one place that can, and only for a screen with no app on it)."""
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
            try:
                self.docker.start(name)
            except DockerError:
                try:
                    self.docker.remove(name)
                except DockerError:
                    pass
                raise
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

        Stopped and removed: sockets and state live in the shared volume, not
        in the container, and keeping them left exited containers piling up
        for every device that ever connected.
        """
        apps = self.docker.list({"couchdogs.screen": device})
        for entry in apps:
            if entry.get("State") not in RUNNING_STATES or "couchdogs.app" not in (entry.get("Labels") or {}):
                continue
            name = _name(entry)
            with closing(name):  # no pass freezes it during its grace
                if is_paused(entry):
                    # A frozen app runs again first, so it writes its config on
                    # the way out and Docker removes it (ADR 0037).
                    try:
                        self.docker.unpause(name)
                    except DockerError as e:  # a join woke it meanwhile
                        log(f"{device}: unfreezing {name}: {e}")
                self.docker.stop(name, 15)
                self.docker.remove(name)
            self.padd.forget(name)
        shell = f"couchdogs-{device}-shell"
        self.padd.forget(shell)
        for name in (shell, f"couchdogs-screen-{device}"):
            if self.docker.inspect(name) is not None:
                self.docker.stop(name, 15)
                self.docker.remove(name)
                self.padd.forget(name)
        with self._lock:
            self._runners.pop(device, None)
            self._seen.discard(device)
            self._streaming.discard(device)
            self._sourced.pop(device, None)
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
