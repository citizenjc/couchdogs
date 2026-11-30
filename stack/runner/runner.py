"""The runner: starts, fronts and stops app containers on a screen.

State lives in Docker, not here: every app container carries labels
(couchdogs.screen/app/appid/started, see spec.py), so a restarted runner
rebuilds what is running from them, and takes what is in front from the
screen's baselayer. The only things kept in memory are which app is in front,
which app was launched in the last minute (new windows without a machine
go to it) and since when each app has been out of sight (the 10 s before it
is frozen).

The TV must never stay black: reconcile() runs every second, removes app
containers that exited (ES-DE "Quit", a crash, an OOM kill at the cap),
brings the shell back when the app in front is gone, sets the baselayer
again whenever the screen lost it (a restarted screen starts with none and
shows nothing), and tells padd the front again (a restarted padd knows none
and routes the pads nowhere). An install with no TV (TV=off in .env, ADR
0032) has no screen to keep up: its runner is the household's (store,
wizard, settings) and reconcile does nothing.

The TV can show a device's screen (M6c step 2): a viewer container
(viewer.py) runs on it as app "watch", put in front like an app. Home, any
other front, or the viewer exiting ends it; which device it shows is read
back from the container's label, so a restart converges.

Memory: COUCHDOGS_MEM_BUDGET covers every app the runner starts; each
running app counts its recipe's mem_limit, which is also its container cap
(the viewer its own fixed cap).

An app nobody can see for 10 s is frozen (ADR 0037). Seen means in front
on a screen somebody sees: the TV's own screen always, a device's screen while
its device streams it, a device joined it or the TV shows it. So an app behind
the front is frozen on every screen, and the app in front of a device screen
whose device left is frozen too. Playback and downloads pause; memory, pads
and network sessions stay, and every path that needs the app (front, a join,
the TV showing it, its device coming back, a stop) unfreezes it first. The
home says "Paused" for it.

Containers are stopped with a 15 s grace (apps write config on exit) and
removed without their volumes.

The Store (M7a): installed means the recipe's image is in Docker, so the home
lists only the apps that can start now and the store lists the rest with what
it would take (install, update, waiting, installing, failed). One Installer
(install.py) serves every screen's runner: an image belongs to the household,
not to a screen.
"""
import json
import mimetypes
import os
import socket
import sys
import threading
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Mapping

import storeindex
from dockerapi import Docker, DockerError
from focus import SHELL_APPID, Screen, assign
from household import Household
from install import DEFAULT_STATE_DIR, Installer, StoreApp
from recipes import STORE_KINDS, Recipe, RecipeError, uses
from sizes import ConfigError, parse_size
from spec import GID, UID, USER, container_spec, drop_missing_bind, missing_bind_source
from images import core_image
from viewer import VIEWER_APP, WATCH_LABEL, viewer_spec

SCREEN = "tv"
TV_SCREEN = "couchdogs-screen-tv-1"  # compose project couchdogs, service screen-tv
# A device screen's name (the paired client's), a label on its screen container.
NAME_LABEL = "couchdogs.name"
FIRST_APPID = 1000
STARTING_WINDOW = 60  # s: untagged windows go to the app launched this recently
GONE_STATES = ("exited", "dead")  # "created" is a launch in progress
# A frozen app (ADR 0037): the daemon's list says "paused" for it, and it is
# still a running app in every other way (its memory, its pads, its place).
PAUSED_STATE = "paused"
RUNNING_STATES = ("running", PAUSED_STATE)
# An app out of sight this long is frozen. Long enough that Home and straight
# back into an app costs nothing.
FREEZE_AFTER = 10
# A launched app put in front whose window Gamescope never focuses this long
# is stuck: the baselayer shows the app while the screen still shows the
# shell, so the TV freezes and no input reaches anything. 45 s is generous on
# purpose: Steam and ES-DE can take many seconds to open, and stopping a slow
# app that would have shown shortly after is worse than the dead picture.
UNSHOWN_AFTER = 45
# Containers being stopped now, by any screen's runner or a device screen's
# idle stop (screens.py): a stop waits up to its 15 s grace while the app
# writes its config on the way out (Steam takes seconds), and freezing it
# half way would cut that short. Never frozen while in here.
_closing: set[str] = set()
_closing_lock = threading.Lock()
DEFAULT_BUDGET = "8g"
# An icon from the verified index's cache: a small image, not a download.
MAX_ICON = 2 * 1024 * 1024
# The runner's mount of DATA_DIR/apps: it makes each app's home here before
# the first start (Docker would create it root-owned).
APPS_DIR = "/couchdogs/apps"
PADD_TIMEOUT = 2
GB = 1024**3
# A screen restart (ADR 0016: a GPU reset ends Gamescope and every app on it)
# reopens the app that was in front: an app gone within this many seconds of
# the screen coming back went with it.
SCREEN_RESTART_WINDOW = 30
# At most one reopen per app per this many seconds, so an app that resets the
# GPU at every start cannot loop; the next one waits for the player.
REOPEN_EVERY = 600
# The TV home not on screen for BLANK_AFTER (screen up, baselayer the shell's,
# no focused app) restarts the TV screen, at most BLANK_SCREEN_MAX times per
# BLANK_SCREEN_EVERY; past that it waits. Gamescope only lights HDMI once
# something is focused, so this is a blank TV. Seen after screen recreates on
# 2026-11-17: Gamescope listed the kiosk window as focusable for 769 and still
# focused nothing; a kiosk restart did not help, a screen restart did. An
# earlier rule (one screen restart per 10 min, the kiosk otherwise) left a TV
# blank for over a minute when it went blank again soon after, as after two
# picture size changes in a row.
BLANK_AFTER = 30
BLANK_SCREEN_EVERY = 600
BLANK_SCREEN_MAX = 3


def log(message: str):
    print(f"runner: {message}", file=sys.stderr, flush=True)


def tv_on(env: Mapping[str, str]) -> bool:
    """Whether this install has a TV (ADR 0032).

    `TV=off` in .env means compose left screen-tv and the TV's shell out, so
    nothing may watch, drive or show anything on a TV screen. A missing key
    means on: an install made before the setting kept its TV.
    """
    return (env.get("TV") or "on").strip().lower() != "off"


def _web_port(env) -> int:
    try:
        port = int(env.get("WEB_PORT") or 8970)
    except ValueError:
        return 8970
    return port if 0 < port < 65536 else 8970


def _web_address(env) -> str | None:
    """Where the household page answers, for a screen to show and draw as a QR:
    WEB_URL when the owner set one, else the host's LAN address that setup
    found (the shell adds the port). None when neither is known.
    """
    url = (env.get("WEB_URL") or "").strip()
    if url:
        return url
    address = (env.get("HOST_ADDRESS") or "").strip()
    return "http://" + address if address else None


class RunnerError(Exception):
    """A launch or stop the shell should explain to the person on the couch."""


class RunnerBusy(RunnerError):
    """The app runs on another screen. `busy` says where, and what the shell
    can offer: join that screen, or (copies: many) start a copy of its own."""

    def __init__(self, message: str, busy: dict):
        super().__init__(message)
        self.busy = busy


class WrongCode(RunnerError):
    """A login or session the household's sign-in code does not back (401)."""


class HouseholdConflict(RunnerError):
    """The request is right but the household's state refuses it (409)."""


class StoreBusy(RunnerError):
    """The app cannot be removed now (409): it runs on a screen, or an install
    of it is in flight."""


class PaddClient:
    """Tells padd which container gets the pads. Never raises: if padd is
    down the picture must still switch, the pads follow once it is back."""

    def __init__(self, url: str):
        self.url = url.rstrip("/")

    def _post(self, path: str, body: dict):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=PADD_TIMEOUT) as resp:
                resp.read()
        # Anything, not only OSError: a garbled reply (http.client's
        # BadStatusLine) would otherwise escape reconcile and stop the loop
        # that brings the TV Home.
        except Exception as e:  # noqa: BLE001
            log(f"padd {path} failed: {e!r}")

    def front(self, screen: str, container: str, gesture: str, pads: str = "all"):
        self._post("/front", {"screen": screen, "container": container, "gesture": gesture,
                              "pads": pads})

    def forget(self, container: str):
        self._post("/forget", {"container": container})

    def joins(self, joins: dict[str, str]):
        """The whole device -> joined screen map (M6c step 1)."""
        self._post("/joins", {"joins": joins})


def _gb(size: int) -> str:
    return f"{size / GB:g}"


def _name(entry: dict) -> str:
    return (entry.get("Names") or ["/"])[0].lstrip("/")


def is_paused(entry: dict) -> bool:
    """Whether a container list entry is a frozen app (ADR 0037).

    Docker reports "paused" in State; its human Status line ends in "(Paused)"
    too, which costs nothing to accept as well.
    """
    return entry.get("State") == PAUSED_STATE or "(Paused)" in str(entry.get("Status") or "")


@contextmanager
def closing(name: str):
    """Marks a container as being stopped, so no runner freezes it meanwhile."""
    with _closing_lock:
        _closing.add(name)
    try:
        yield
    finally:
        with _closing_lock:
            _closing.discard(name)


def _is_closing(name: str) -> bool:
    with _closing_lock:
        return name in _closing


def _free_appid(used: set[int]) -> int:
    return next(i for i in range(FIRST_APPID, FIRST_APPID + len(used) + 1) if i not in used)


def _int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Runner:
    def __init__(self, env: Mapping[str, str], docker: Docker, screen: Screen,
                 padd: PaddClient, clock=time.time, screen_id: str = SCREEN,
                 budget_lock: threading.Lock | None = None,
                 installer: Installer | None = None,
                 store: storeindex.StoreIndex | None = None,
                 input_socket: Path | None = None):
        self.env = env
        self.docker = docker
        self.screen = screen
        self.padd = padd
        self.clock = clock
        # The TV is compose's screen-tv. A remote device gets a screen of its
        # own (screens.py); the rest of this class works the same for both.
        self.screen_id = screen_id
        # Whether the household has a TV, and whether this runner drives a
        # screen at all (ADR 0032). Without a TV the runner is still the
        # household's (store, wizard, settings): it just has no screen, so it
        # watches nothing and puts nothing in front.
        self.tv_present = tv_on(env)
        self.has_screen = screen_id != SCREEN or self.tv_present
        # The store's signed index and its cache: the only source of recipes
        # (ADR 0030). One instance for the household, shared with the
        # Installer (main builds it once and screens.py hands both to device
        # runners), so every screen sees one cache and one fetch.
        self.storeindex = store or (installer.store if installer is not None
                                    else storeindex.StoreIndex(env))
        budget = env.get("COUCHDOGS_MEM_BUDGET") or DEFAULT_BUDGET
        try:
            self.budget = parse_size(budget)
        except ConfigError:
            raise RunnerError(f"COUCHDOGS_MEM_BUDGET: cannot read size {budget!r} (use e.g. 8g)") from None
        self.shell_container = f"couchdogs-{self.screen_id}-shell"
        # One launch or stop at a time, so two presses cannot start two copies.
        # Held through a pull (minutes): Home and reconcile do not wait for it.
        self._launch_lock = threading.Lock()
        # The memory budget covers every screen, so the budget check, the appid
        # choice, stopping for room and the create are one step across screens.
        # Shared by the TV runner and every device screen's runner; never held
        # through a pull (a cold pull must not block another screen's launch).
        self._budget_lock = budget_lock or threading.Lock()
        # One Installer for the whole household (main() builds it, screens.py
        # hands it to device runners): an image is shared by every screen, so a
        # device's store must see the TV's queue. Built here when absent, so a
        # bare Runner still has a store; both read the same token and key.
        self.installer = installer or Installer(env, docker, store=self.storeindex)
        # The household's sign-in code and wizard state, in DATA_DIR/runner
        # beside settings.json. The TV runner's is the one the API serves.
        self.household = Household(Path(env.get("STATE_DIR") or DEFAULT_STATE_DIR) / "household.json")
        # The wizard POST checks "still due", queues and finishes as one step,
        # so two phones submitting at once cannot both queue installs.
        self._wizard_lock = threading.Lock()
        # Guards the front and _launched; held across baselayer writes so a
        # Home press and reconcile cannot undo each other (X calls are bounded).
        self._lock = threading.Lock()
        self._front: str | None = None  # app id in front, None = the shell
        self._front_appid = SHELL_APPID  # the baselayer the screen should have
        self._front_pads = (self.shell_container, "short", "all")  # (container, gesture, pads) padd should route to
        # Serializes telling padd the front: a reconcile pass that read the
        # front just before a switch cannot send the old one after the new.
        self._padd_lock = threading.Lock()
        # The screen's couchdogs-input socket (ADR 0028): the runner tells its
        # daemon the touch mode of the app in front. None for a bare Runner
        # (tests, the household) or an install with no screen.
        self.input_socket = input_socket
        # Whether the last touch-mode send failed: a daemon that is down or
        # restarting is one log line per failure streak, not one per pass.
        self._input_warned = False
        self._launched: tuple[int, float] | None = None  # (appid, when)
        # Whether the app launched last was ever focused on this screen, and
        # whether the unshown watchdog already acted on it: together they stop
        # a slow launch from being killed after it did show, or twice.
        self._launch_shown = False
        self._unshown_stopped: str | None = None
        # Gamescope's focused appid as of the last reconcile pass. The page
        # polls state() and must not cost an X call per poll; a second old is
        # fine for "is the app's window up yet".
        self._focused: int | None = None
        self._screen_up: bool | None = None
        # When this screen last came up without a baselayer (a fresh Gamescope),
        # the app to reopen once it is back, and when each app was last reopened.
        self._screen_fresh_at: float | None = None
        self._reopen: str | None = None
        self._reopened: dict[str, float] = {}
        # Apps still running when a fresh Gamescope came up: they lost their
        # display but did not die with it (Plex did not), so they are stopped
        # on the next pass that owns the containers.
        self._stale: set[str] = set()
        # Blank home watchdog (TV only): since when, what was tried, and when
        # the screen was last restarted for it.
        self._blank_since: float | None = None
        self._blank_screens: list[float] = []  # watchdog restarts of the screen
        # How a reopen runs: on its own thread, since a launch may pull for
        # minutes and the 1 s loop must not wait (tests run it inline).
        self._start = lambda fn: threading.Thread(target=fn, daemon=True).start()
        # Whether this screen could join `screen` (set by screens.py, which
        # knows the pictures): the shell offers it in a busy answer.
        self.join_ok = lambda screen: False
        # Whether somebody sees this device screen now: its device streams it,
        # a device joined it, the TV shows it (set by screens.py, which knows
        # those). Never asked for the TV, whose own screen is always seen. True
        # until set: a bare Runner never freezes the app in front.
        self.someone_looks = lambda: True
        # app id -> since when a pass has seen it out of sight on this screen
        # (ADR 0037): the 10 s before it is frozen.
        self._unseen: dict[str, float] = {}
        # Called (outside the lock) when an app's window first shows on this
        # screen: screens.py gives the screen its one-time Controls hint there,
        # not at the launch, because a slow app (Steam: 7 s) would open just as
        # a hint sent at the launch ran out, so it read as a flash (ADR 0033).
        self.on_shown = lambda: None
        self._shown_app: str | None = None  # the app on_shown was last called for
        # A short notice on this screen's pill, set by screens.py (a toast).
        # No-op for a bare Runner and for tests that do not look at it.
        self.notify = lambda text: None
        self._recover()

    # --- Reading state ---------------------------------------------------

    def _catalogue(self) -> tuple[list[StoreApp], list[str], str | None]:
        """The verified cache's apps, its broken-recipe lines, the store line.

        A StoreApp carries what only the index knows: the source a pulled
        image must be labelled with, and the extracted build folder.
        """
        recipes_by_id, errors, _icons, builds, store_error = self.storeindex.load()
        entries = self.storeindex.entries()
        apps = []
        for recipe in recipes_by_id.values():
            entry = entries.get(recipe.id) or {}
            source = entry.get("source")
            pull = entry.get("image")
            apps.append(StoreApp(recipe, source=source if isinstance(source, str) else "",
                                 build_folder=builds.get(recipe.id),
                                 pull_ref=pull if isinstance(pull, str) else ""))
        return apps, errors, store_error

    def _recipes(self) -> tuple[dict[str, Recipe], list[str]]:
        apps, errors, _store_error = self._catalogue()
        return {app.recipe.id: app.recipe for app in apps}, errors

    def _apps(self, containers: list[dict] | None = None) -> list[dict]:
        """App containers this runner started, on any screen, any state."""
        if containers is None:
            containers = self.docker.list({})
        return [c for c in containers
                if {"couchdogs.screen", "couchdogs.app", "couchdogs.appid"} <= set(c.get("Labels") or {})]

    def _running(self, apps: list[dict], all_screens: bool = False) -> dict[str, dict]:
        """Running app containers by app id (this screen's, or every screen's).

        A frozen app is running: it was paused, not stopped (ADR 0037).
        """
        return {c["Labels"]["couchdogs.app"]: c for c in apps
                if c.get("State") in RUNNING_STATES
                and (all_screens or c["Labels"]["couchdogs.screen"] == self.screen_id)}

    def _container(self, app_id: str) -> str:
        return f"couchdogs-{self.screen_id}-{app_id}"

    def _recover(self):
        """Front app from the screen's baselayer, if it names a running app.
        padd is told the front either way, the shell included: it routes
        nothing until it knows one.

        A runner with no TV (ADR 0032) has no screen to read and no front to
        tell padd: the household's work starts from its home instead.
        """
        if not self.has_screen:
            return
        try:
            self._recover_front()
        finally:
            self._send_front()

    def _recover_front(self):
        try:
            running = self._running(self._apps())
        except DockerError as e:
            log(f"cannot read app containers at start: {e}")
            return
        base = self.screen.baselayer()
        recipes, _ = self._recipes()
        for app_id, c in running.items():
            if _int(c["Labels"]["couchdogs.appid"], -1) == base:
                recipe = recipes.get(app_id)
                self._front, self._front_appid = app_id, base
                self._front_pads = (_name(c), recipe.home_gesture if recipe else "short",
                                    recipe.pads if recipe else "all")
                # A frozen app in front runs again at once: padd plugs the pads
                # in as soon as it hears the front (ADR 0037).
                self._unpause(_name(c))
                log(f"recovered: {app_id} in front")
                return
        if running:
            log(f"recovered: {', '.join(sorted(running))} running, shell in front")

    def _send_front(self):
        """Tells padd which container gets the pads: the latest front, read
        under the padd lock so sends never overtake each other."""
        if not self.has_screen:  # no TV: there is no screen whose pads these are
            return
        with self._padd_lock:
            with self._lock:
                container, gesture, pads = self._front_pads
            self.padd.front(self.screen_id, container, gesture, pads)
            self._send_touch_mode()

    def touch_mode(self) -> str:
        """The touch mode for the app in front: scroll in the shell and in
        watch apps, drag everywhere else, including a front with no recipe
        (the viewer) so games keep today's one-finger drag."""
        front = self.front()
        if front is None:
            return "scroll"
        recipes, _ = self._recipes()
        recipe = recipes.get(front)
        return recipe.touch if recipe is not None else "drag"

    def _send_touch_mode(self):
        """Tells the screen's input daemon the front's touch mode.

        Re-sent on every _send_front (each reconcile pass too): a daemon that
        restarted starts in drag and needs to hear the mode again. Never
        blocks or raises: a missing or full daemon socket is one log line per
        failure streak, not one per pass."""
        if self.input_socket is None:
            return
        message = json.dumps({"op": "touch-mode", "mode": self.touch_mode()}).encode("utf-8")
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            # Never wait: a hung daemon's full queue is a lost mode, not a
            # runner thread stuck behind it.
            sock.setblocking(False)
            try:
                sock.sendto(message, str(self.input_socket))
            finally:
                sock.close()
            self._input_warned = False
        except OSError as e:
            if not self._input_warned:
                self._input_warned = True
                log(f"{self.screen_id}: no input daemon on {self.input_socket}: {e}")

    def front(self) -> str | None:
        with self._lock:
            return self._front

    def front_title(self) -> str | None:
        """The title of the app in front, or None while the shell is."""
        front = self.front()
        if front is None:
            return None
        recipes, _ = self._recipes()
        if front in recipes:
            return recipes[front].title
        return front  # the viewer, or a recipe edited away meanwhile

    def watching(self) -> str | None:
        """The device whose screen the TV shows: its viewer is in front and runs."""
        if self.front() != VIEWER_APP:
            return None
        info = self.docker.inspect(self._container(VIEWER_APP)) or {}
        if not (info.get("State") or {}).get("Running"):
            return None
        return ((info.get("Config") or {}).get("Labels") or {}).get(WATCH_LABEL)

    def running(self) -> set[str]:
        """The app ids running on this screen, frozen ones too (ADR 0037).

        One container list and no image inspect, so a 1 s pass can ask it: the
        runner's state() is the page's, and lists every installed app.
        """
        return set(self._running(self._apps()))

    def state(self) -> dict:
        """Apps for the shell's page: the ones installed here. Reads only: the
        page polls it."""
        catalogue_apps, errors, _store_error = self._catalogue()
        errors = list(errors)
        # A build folder can go with a repo edit. Say it where the other broken
        # recipes are said, before anyone presses Install: the household can do
        # nothing about it from the TV.
        for app in catalogue_apps:
            problem = self._app_problem(app)
            if problem is not None and problem not in errors:
                errors.append(problem)
        # One image_inspect per recipe (two to five of them): the container list
        # does not say which images are loaded, and the page is polled, not a
        # hot path.
        installed: dict[str, Recipe] = {}
        for app in catalogue_apps:
            recipe = app.recipe
            try:
                present = self.docker.image_inspect(recipe.image) is not None
            except DockerError as e:
                # A daemon hiccup must not empty the home: keep the app listed
                # (a launch then says what is wrong) and say it once.
                if str(e) not in errors:
                    errors.append(str(e))
                present = True
            if present:
                installed[recipe.id] = recipe
        try:
            apps = self._apps()
        except DockerError as e:
            apps = []
            errors.append(str(e))
        # One copy per app (ADR 0027): an app running on another screen is not
        # running here; its tile says where ("on"), and A offers Join / Close.
        # Keyed per screen first, so a stray copy elsewhere never hides this
        # screen's own.
        running = self._running(apps)
        elsewhere = {app_id: c["Labels"]["couchdogs.screen"]
                     for app_id, c in self._running(apps, all_screens=True).items()
                     if app_id not in running}
        paused = {app_id for app_id, c in running.items() if is_paused(c)}
        with self._lock:
            front = self._front
            # "front" flips at launch, when only the baselayer is set; the
            # app's window can take many seconds. "shown" waits for Gamescope
            # to focus it, so the page keeps its start card up until then.
            on_screen = front is not None and self._focused == self._front_appid
        # "kind" (watch, play) lets the page group its tiles like the Store's
        # (GROUP_BY_KIND in shell.js); an app outside the Store has none. The
        # icon comes from the verified cache, through this API (ADR 0030).
        tiles = [{"id": r.id, "title": r.title, "icon": f"/api/store/icon/{r.id}",
                  "kind": r.store.kind if r.store is not None else None,
                  "running": r.id in running, "paused": r.id in paused,
                  "front": r.id == front,
                  "shown": on_screen and r.id == front,
                  "on": elsewhere.get(r.id)}
                 for r in installed.values()]
        return {"apps": tiles, "errors": errors}

    # --- The Store (M7a) -------------------------------------------------

    def _store_recipe(self, app_id: str) -> Recipe:
        recipes, _ = self._recipes()
        recipe = recipes.get(app_id)
        if recipe is None:
            raise RunnerError(f"no app {app_id!r} (see the errors line for broken recipes)")
        if recipe.store is None:
            # Without a store block the recipe is not ours to install or remove.
            raise RunnerError(f"{recipe.title} is not in the Store")
        return recipe

    def _app_problem(self, app: StoreApp) -> str | None:
        """A build folder the app cannot build from, said in the home's errors.

        Only a folder: a pull app's problem is the install's (no token, no
        index entry, a failed signature), not a broken repo folder.
        """
        store = app.recipe.store
        if store is None or store.build is None:
            return None
        return self.installer.ready(app)

    def _store_apps(self) -> tuple[list[StoreApp], list[str], str | None]:
        # A Store page draws the cache and asks for a fetch; never the other
        # way round. The TV must not wait on the internet for its home, and a
        # fetch that cannot start (no token, no index) is said at once.
        self.storeindex.start_refresh()
        apps, errors, store_error = self._catalogue()
        return apps, errors, store_error or self.storeindex.offline_error()

    def icon(self, app_id: str) -> tuple[bytes, str] | None:
        """A cached icon of an app the verified index lists, and its type.

        The id is looked up in the index and the file name comes from that
        entry, so nothing from the request ever becomes a path.
        """
        entry = self.storeindex.entries().get(app_id)
        if entry is None or not isinstance(entry.get("icon"), str):
            return None
        icon = entry["icon"]
        if "/" in icon or "\\" in icon or icon in (".", ".."):
            return None  # refresh() refuses these; belt and braces
        try:
            data = (self.storeindex.store / "icons" / app_id / icon).read_bytes()
        except OSError:
            return None
        if len(data) > MAX_ICON:
            return None
        ctype = mimetypes.guess_type(icon)[0] or "application/octet-stream"
        return data, ctype

    def _store_recipe(self, app_id: str) -> Recipe:
        return self._store_app(app_id).recipe

    def _store_app(self, app_id: str) -> StoreApp:
        apps, _errors, _store_error = self._catalogue()
        for app in apps:
            if app.recipe.id == app_id:
                if app.recipe.store is None:
                    # Without a store block the recipe is not ours to install
                    # or remove.
                    raise RunnerError(f"{app.recipe.title} is not in the Store")
                return app
        raise RunnerError(f"no app {app_id!r} (see the errors line for broken recipes)")

    def store(self) -> dict:
        """The store's catalogue: every recipe with a store block, and how far
        it is from running here (install, installed, update, waiting,
        installing, failed).

        A Docker failure is not caught: it is a 500 (the daemon is the
        runner's problem, not the household's), not a 400. `store_error` is
        the one line the household sees when the last fetch did not work.
        """
        apps, _errors, store_error = self._store_apps()
        listed = [a for a in apps if a.recipe.store is not None]
        # Watch before Play, the store's two rows, then by title.
        listed.sort(key=lambda a: (STORE_KINDS.index(a.recipe.store.kind),
                                   a.recipe.title.lower()))
        out = []
        for app in listed:
            recipe = app.recipe
            entry = {"id": recipe.id, "title": recipe.title,
                     "icon": f"/api/store/icon/{recipe.id}",
                     "about": recipe.store.about, "kind": recipe.store.kind,
                     "uses": uses(recipe)}
            problem = self.installer.ready(app)
            if problem is not None:
                # The card says why, in the state a press would leave it in, so
                # the reason is on the TV without a multi-GB attempt first (and
                # Options still offers Remove for an image already here).
                out.append({**entry, "size": recipe.store.size, "measured": False,
                            "state": "failed", "progress": None, "error": problem})
                continue
            state, progress, error = self.installer.status(app)
            # An installed app shows what its image really takes; the recipe's
            # estimate stands in until then (and stays the disk check's figure).
            measured = self.installer.measured_size(recipe.id)
            out.append({**entry, "size": measured or recipe.store.size,
                        "measured": measured is not None, "state": state,
                        "progress": progress, "error": error})
        return {"apps": out, "store_error": store_error}

    def install(self, app_id: str) -> dict:
        """Queue the app's install: a verified pull, or a build (ADR 0030).

        An InstallError travels on: it carries the status to answer with (507
        no disk space, 400 an app that cannot install). A second press for an
        app already queued or installing is not an error.
        """
        app = self._store_app(app_id)
        self.installer.request(app)
        log(f"{app_id}: install requested")
        return {"queued": app.recipe.id}

    # --- The household and the first-run wizard (M7c) ---------------------

    def _wizard_due(self) -> bool:
        """The wizard shows once: never after it was finished, and never on a
        host that already has a catalogue app (the owner's upgrade path).

        "Installed" is what the store reports (an image here, even one due an
        update), not a second notion of it.
        """
        if self.household.wizard_done:
            return False  # the common case: no Docker call per poll
        return not any(a["state"] in ("installed", "update") for a in self.store()["apps"])

    def household_view(self) -> dict:
        view = {"wizard": False, "watch": [], "play": [], "web_port": _web_port(self.env)}
        web_url = _web_address(self.env)
        if web_url:
            # The shell only knows its devices' addresses, not the host's.
            view["web_url"] = web_url
        if self._wizard_due():
            view["wizard"] = True
            catalogue = self.store()
            # With no token (or an unreachable store) the wizard says so on the
            # card instead of drawing two empty pages.
            view["store_error"] = catalogue["store_error"]
            for kind in STORE_KINDS:
                view[kind] = [{k: a[k] for k in ("id", "title", "icon", "about", "size")}
                              for a in catalogue["apps"] if a["kind"] == kind]
        return view

    def household_wizard(self, apps) -> dict:
        """Finish the wizard: queue the installed picks.

        Everything that can be refused is refused before anything changes: a
        bad id is a 400 and a pick that cannot build or does not fit on the
        disk (all picks together) is the installer's answer, so the wizard
        stays due after any refusal. The wizard sets no code: the household has
        one already, on every home's Settings (ADR 0031).
        """
        if not isinstance(apps, list) or not all(isinstance(a, str) for a in apps):
            raise RunnerError('expected {"apps": [ids]}')
        ids = list(dict.fromkeys(apps))
        with self._wizard_lock:
            if not self._wizard_due():
                raise HouseholdConflict("the wizard is already done")
            # Checked before anything changes: a bad id is a 400.
            apps = [self._store_app(app_id) for app_id in ids]
            self.installer.check(apps)
            for app_id in ids:
                self.install(app_id)
            self.household.finish_wizard()
        return {"queued": ids}

    def household_code(self, seen=None) -> dict:
        """The code a home's card shows: this minute's, and the window it works in.

        Showing it (rather than only reading it) is what makes a typed code
        count, so the card's poll keeps the window open while it is up. `seen`
        is the last sign-in the card knew of: a poll that arrives after a newer
        one is that card's last, and does not reopen the window the login
        closed (one sign-in per card opening).
        """
        # One instant for both: a code from one minute with the seconds left of
        # the next would stay on the card a whole minute after it changed.
        now = self.household.clock()
        code = self.household.show(now=now, seen=seen)
        # The shell draws the address as it is; with neither WEB_URL nor the
        # host address from setup it says where the page is instead.
        # `last_login` tells a card that saw an older one to close itself, since
        # the sign-in spent the code it shows (ADR 0031).
        return {"code": code, "expires_in": self.household.expires_in(now),
                "address": _web_address(self.env),
                "last_login": self.household.last_login()}

    def household_login(self, code) -> dict:
        token = self.household.login(code)
        if token is None:
            if not self.household.shown():
                # A guess with no code on any screen: worth saying in the log,
                # and never the code itself.
                log("sign-in code typed while no screen shows one")
            raise WrongCode("wrong sign-in code")
        return {"token": token}

    def household_session(self, token) -> dict:
        if not self.household.session_ok(token):
            raise WrongCode("not signed in")
        return {}

    def household_signout(self) -> dict:
        """End every browser's session: the runner's secret is new (ADR 0031)."""
        self.household.sign_out()
        log("household: signed out every browser")
        return {}

    def remove_app(self, app_id: str) -> dict:
        """Remove the app's image, so it leaves the home.

        That is all: never a container's volumes, a profile folder or a
        household folder. An image something still uses is refused, so the app
        must not run on any screen and must not be installing.

        The running check and the delete are under the budget lock, which a
        launch holds from before it decides what to stop until its container
        runs. Without it a launch that had checked its image would find it gone
        at create, after it had stopped other apps to make room.
        """
        recipe = self._store_recipe(app_id)
        if self.installer.busy(app_id):
            raise StoreBusy(f"{recipe.title} is installing: remove it when the install finishes")
        with self._budget_lock:
            running = self._running(self._apps(), all_screens=True)
            if app_id in running:
                screen = running[app_id]["Labels"]["couchdogs.screen"]
                where = "the TV" if screen == SCREEN else f"screen {screen!r}"
                raise StoreBusy(f"{recipe.title} is running on {where}: close it first")
            try:
                if self.docker.image_inspect(recipe.image) is None:
                    # Already gone (removed from another screen between two
                    # polls): what was asked for is true, so it is not an error.
                    log(f"{app_id}: no image left to remove")
                else:
                    self.docker.remove_image(recipe.image)
                    log(f"{app_id}: removed image {recipe.image}")
            except DockerError as e:
                # Docker's own text names container ids: log it, never return it.
                log(f"{app_id}: removing {recipe.image} failed: {e}")
                if e.status == 404:
                    pass  # lost between the inspect and the delete: still gone
                elif e.status == 409:
                    # A container that is still shutting down holds the image;
                    # reconcile removes it within a second.
                    raise StoreBusy(f"{recipe.title} is still closing, try again in a moment") from None
                else:
                    raise RunnerError(f"{recipe.title} could not be removed (see the runner log)") from None
        return {"removed": app_id}

    # --- Front and Home --------------------------------------------------

    def _set_baselayer(self, appid: int):
        if not self.screen.set_baselayer(appid):
            log(f"could not set the baselayer to {appid} (screen down?); reconcile retries")

    def _show(self, app_id: str | None, container: str, appid: int, gesture: str, pads: str = "all"):
        if app_id is not None:
            # Before it is in front, before padd is told: a frozen app must run
            # again before it can be seen or get its pads (ADR 0037).
            self._unpause(container)
        with self._lock:
            if appid != self._front_appid:
                # The cached focus is about the old front: do not let it say
                # the new one is shown before the next pass looks.
                self._focused = None
            self._front, self._front_appid = app_id, appid
            self._front_pads = (container, gesture, pads)
            if self.has_screen:  # no TV (ADR 0032): no screen to put it on
                self._set_baselayer(appid)
        self._send_front()

    def go_home(self) -> dict:
        if not self.has_screen:
            # No TV (ADR 0032): nothing to put in front, and no join can point
            # at a TV screen that is not there, so this is the household home.
            return self.state()
        self._show(None, self.shell_container, SHELL_APPID, "short")
        self._drop_viewer()
        return self.state()

    def _drop_viewer(self):
        """Home ends watching a device: its sound must stop with its picture.
        Reconcile removes a viewer left behind another front."""
        name = self._container(VIEWER_APP)
        try:
            if self.docker.inspect(name) is not None:
                log(f"removing {name}")
                self._remove(name, stop=True)
        except DockerError as e:  # the next pass tries again
            log(f"could not remove {name}: {e}")

    # --- Frozen apps (ADR 0037) -------------------------------------------

    def _is_paused(self, name: str) -> bool:
        """Whether that container is frozen now (one Docker inspect)."""
        info = self.docker.inspect(name) or {}
        return bool((info.get("State") or {}).get("Paused"))

    def _unpause(self, name: str) -> bool:
        """Lets a frozen app run again, saying so once. Never raises.

        Called before anything needs the app: it comes to front, its screen
        gets a watcher, it is stopped, or the runner finds it in front after a
        restart. Pads are plugged with `docker exec`, which the daemon refuses
        on a frozen container, hence before padd hears the front.
        """
        try:
            if not self._is_paused(name):
                return False
            self.docker.unpause(name)
        except DockerError as e:
            log(f"could not unfreeze {name}: {e}")
            return False
        log(f"unfreezing {name}")
        return True

    def thaw(self):
        """Lets the app in front run again, if it was frozen: somebody is about
        to see this screen (a device joins it, the TV shows it, its device comes
        back). Called before the picture reaches them, so the first frame is a
        live one, and before padd plugs their pads in (ADR 0037).

        Only the front: an app behind it is still out of sight. The 10 s start
        again from here, so a pass that has not heard of the new watcher yet
        cannot freeze it straight back."""
        front = self.front()
        if front is None:
            return
        with self._lock:
            self._unseen.pop(front, None)
        self._unpause(self._container(front))

    def _freeze(self, running: dict[str, dict]):
        """Freezes the apps nobody has seen for FREEZE_AFTER s (ADR 0037).

        Seen is only the app in front, and only on a screen somebody sees: the
        TV's own screen always (it is on the wall), a device's screen while its
        device streams it, a device joined it or the TV shows it. Everything
        else is out of sight: every app behind a front, and the app in front of
        a device screen whose device left. Freezing (Docker pause, the cgroup
        freezer) pauses playback and downloads but keeps memory, pads and
        network sessions, so whatever brings the app back unfreezes it instead
        of starting it again. The 10 s make Home and straight back cost
        nothing; an app being stopped is never frozen (`closing`).
        """
        front = self.front()
        seen = None
        if front in running and (self.screen_id == SCREEN or self.someone_looks()):
            seen = front
            if is_paused(running[front]):
                # The app somebody sees always runs (a runner that found it
                # frozen in front after a restart, or a watcher this pass
                # heard of before thaw() ran, gets here too).
                self._unpause(_name(running[front]))
        if all(app_id == seen for app_id in running):
            # Nothing out of sight (an idle home, or only the app on screen):
            # no Docker call at all.
            with self._lock:
                self._unseen.clear()
            return
        now = self.clock()
        for app_id, c in running.items():
            name = _name(c)
            if app_id == seen or is_paused(c) or _is_closing(name):
                with self._lock:
                    self._unseen.pop(app_id, None)
                continue
            with self._lock:
                since = self._unseen.setdefault(app_id, now)
            if now - since < FREEZE_AFTER:
                continue
            try:
                self.docker.pause(name)
            except DockerError as e:
                log(f"could not freeze {name}: {e}")
                continue
            where = "behind the front" if app_id != front else "in front of a screen nobody sees"
            log(f"freezing {name}: {where} for {int(now - since)} s")
            with self._lock:
                self._unseen.pop(app_id, None)
        with self._lock:
            # An app stopped meanwhile is gone from the list.
            self._unseen = {a: t for a, t in self._unseen.items() if a in running}

    # --- Launch and stop -------------------------------------------------

    def _ensure_home(self, recipe: Recipe) -> None:
        """Make the app's home folder, and the folders a mount target needs
        inside it, owned by the app user.

        A mount target under /home/retro (Steam's games folder) is a mountpoint
        inside the home bind: Docker would create the missing folders on the
        way as root, and the app could not write beside them. Done on every
        launch, since the home may exist already.
        """
        apps = Path(APPS_DIR)
        if not apps.is_dir():
            # No parents=True here: a missing mount would be made inside the
            # runner container, and Docker would then make a root-owned
            # DATA_DIR/apps/<id> on the host.
            raise RunnerError(f"{APPS_DIR} is not there: the runner must mount DATA_DIR/apps "
                              "(check the compose file and DATA_DIR in .env)")
        home = apps / recipe.id
        wanted = [home]
        prefix = f"/home/{USER}"
        for mount in recipe.mounts:
            target = PurePosixPath(mount.target)
            if target == PurePosixPath(prefix) or PurePosixPath(prefix) not in target.parents:
                continue
            rel = target.relative_to(prefix)
            wanted += [home.joinpath(*rel.parts[:n]) for n in range(1, len(rel.parts) + 1)]
        for folder in wanted:
            if folder.is_dir():
                continue
            try:
                folder.mkdir(mode=0o755)
                os.chmod(folder, 0o755)  # mkdir's mode is cut by the umask
                os.chown(folder, UID, GID)
            except OSError as e:
                raise RunnerError(f"cannot make {folder}: {e}") from None
            log(f"made {folder} for {recipe.id}")

    def _size(self, entry: dict, recipes: dict[str, Recipe]) -> int:
        app_id = entry["Labels"]["couchdogs.app"]
        if app_id in recipes:
            return recipes[app_id].mem_limit
        # Recipe removed since: its container cap is what it can use.
        info = self.docker.inspect(_name(entry)) or {}
        return _int((info.get("HostConfig") or {}).get("Memory"))

    def _to_stop(self, need: int, running: dict[str, dict], recipes: dict[str, Recipe]) -> list[str]:
        """Oldest running apps to stop so `need` more bytes fit the budget."""
        sizes = {a: self._size(c, recipes) for a, c in running.items()}
        free = self.budget - sum(sizes.values())
        out = []
        for app_id in sorted(running, key=lambda a: (_int(running[a]["Labels"].get("couchdogs.started")), a)):
            if free >= need:
                break
            out.append(app_id)
            free += sizes[app_id]
        return out

    def _remove(self, name: str, stop: bool):
        with closing(name):
            # Docker refuses remove (and exec) on a frozen container: unfreeze
            # it first, so a Stop always works and the app writes its config on
            # the way out; `closing` keeps every runner from freezing it again
            # during the grace (ADR 0037).
            self._unpause(name)
            if stop:
                self.docker.stop(name, 15)
            self.docker.remove(name)
        self.padd.forget(name)

    def launch(self, app_id: str, confirm_stop: bool = False, own: bool = False) -> dict:
        with self._launch_lock:
            try:
                return self._launch(app_id, confirm_stop, own)
            except DockerError as e:
                raise RunnerError(str(e)) from None

    def _launch(self, app_id: str, confirm_stop: bool, own: bool) -> dict:
        recipes, _ = self._recipes()
        recipe = recipes.get(app_id)
        if recipe is None:
            raise RunnerError(f"no app {app_id!r} (see the errors line for broken recipes)")
        name = self._container(app_id)
        containers = self.docker.list({})
        apps = self._apps(containers)
        running = self._running(apps)

        if app_id in running:
            appid = _int(running[app_id]["Labels"]["couchdogs.appid"])
            # Opening a running app again is a fresh wait for its window: the
            # unshown watchdog must time this attempt, not the first launch.
            with self._lock:
                self._launched = (appid, self.clock())
                self._launch_shown = False
                self._unshown_stopped = None
            self._show(app_id, name, appid, recipe.home_gesture, recipe.pads)
            return {"front": app_id}

        # Running on another screen: say where (the shell offers to join it).
        # An app that allows many copies starts one here only when asked to
        # (`own`); a "one" app never does.
        elsewhere = [c for c in apps if c.get("State") in RUNNING_STATES
                     and c["Labels"]["couchdogs.app"] == app_id]
        if elsewhere and (recipe.copies == "one" or not own):
            screen = elsewhere[0]["Labels"]["couchdogs.screen"]
            raise RunnerBusy(f"{recipe.title} is already running on screen {screen!r}",
                             {"screen": screen, "title": recipe.title,
                              "join": bool(self.join_ok(screen)), "own": recipe.copies == "many"})
        if recipe.mem_limit > self.budget:
            raise RunnerError(f"{recipe.title} needs {_gb(recipe.mem_limit)} GB, "
                              f"budget is {_gb(self.budget)} GB (COUCHDOGS_MEM_BUDGET)")
        # A launch never pulls: an image comes from the Store's install, which
        # verifies it first, and a cold pull would hold the launch lock (and
        # the TV's card) for minutes. No image means it was not installed yet.
        if self.docker.image_inspect(recipe.image) is None:
            raise RunnerError(f"{recipe.title} is not installed: install it from the Store")

        with self._budget_lock:
            # Read again under the lock: another screen may have started or
            # stopped an app since the list above, and a store Remove holds this
            # same lock, so the image checked above can be gone by now. Checked
            # here, before anything is stopped: a launch must not cost another
            # app its place for an image that is not there.
            if self.docker.image_inspect(recipe.image) is None:
                raise RunnerError(f"{recipe.title} is not installed: install it from the Store")
            all_running = self._running(self._apps(), all_screens=True)
            stop = self._to_stop(recipe.mem_limit, all_running, recipes)
            if stop and not confirm_stop:
                # The card names where each one runs (ADR 0027): "this screen",
                # "the TV" or the device's name.
                return {"needs_stop": stop,
                        "stop_on": {a: self._where(all_running[a]["Labels"]["couchdogs.screen"])
                                    for a in stop}}

            # Next free appid among the apps that stay running.
            appid = _free_appid({_int(c["Labels"]["couchdogs.appid"])
                                 for a, c in all_running.items() if a not in stop})
            try:
                # Before stopping anything: a missing .env value must not cost a running app.
                name, body = container_spec(recipe, self.screen_id, appid, self.env)
            except RecipeError as e:
                raise RunnerError(f"{recipe.title}: {e}") from None
            # Also before stopping anything: a failure here must not cost one.
            self._ensure_home(recipe)

            for other_id in stop:
                log(f"stopping {other_id} to make room for {app_id}")
                self._stop_locked(_name(all_running[other_id]), other_id)

            if self.docker.inspect(name) is not None:  # exited, not cleaned up yet
                self.docker.remove(name)
            self._create_and_start(recipe, name, body)
            log(f"started {app_id} as {name}, appid {appid}")
            with self._lock:
                self._launched = (appid, self.clock())
                self._launch_shown = False
                self._unshown_stopped = None
        self._show(app_id, name, appid, recipe.home_gesture, recipe.pads)
        return {"started": app_id}

    def _where(self, screen: str) -> str:
        """How the shell names the screen an app runs on, from this screen."""
        if screen == self.screen_id:
            return "this screen"
        if screen == "tv":
            return "the TV"
        try:
            info = self.docker.inspect(f"couchdogs-screen-{screen}")
        except DockerError:
            info = None
        name = (((info or {}).get("Config") or {}).get("Labels") or {}).get(NAME_LABEL)
        # The same fallback as the Join page's titles (screens._title).
        return name or f"Device {screen[-4:]}"

    def _create_and_start(self, recipe: Recipe, name: str, body: dict):
        """Create and start the app; a library folder Docker refuses is dropped.

        Library folders are Mounts binds, so a missing host folder is refused
        rather than made empty (which would write into the household's
        library). One missing ROM system or optional folder must not stop the
        app: drop it, say so, try again. Each pass removes a mount, so this
        ends. A required folder or anything else keeps the error.
        """
        while True:
            try:
                self.docker.create(name, body)
                try:
                    self.docker.start(name)
                except DockerError:
                    self.docker.remove(name)
                    raise
                return
            except DockerError as e:
                source = missing_bind_source(e.message)
                if source is None:
                    raise
                try:
                    dropped = drop_missing_bind(recipe, body, self.env, source)
                except RecipeError as bad:
                    raise RunnerError(f"{recipe.title}: {bad}") from None
                if dropped is None:
                    raise
                log(f"{recipe.title}: {dropped}: {source} does not exist on the host, not mounted")

    def watch(self, device: str, title: str = "") -> dict:
        """Shows `device`'s screen on this one (the TV): a viewer in front,
        replacing any viewer of another device. `device` is checked by the
        caller (screens.py); `title` is its name for the viewer's label."""
        with self._launch_lock:
            try:
                self._watch(device, title)
            except DockerError as e:
                raise RunnerError(str(e)) from None
        return self.state()

    def _watch(self, device: str, title: str):
        viewer_image = core_image("viewer", self.env)
        if self.docker.image_inspect(viewer_image) is None:
            # The runner never pulls: `docker compose pull` fetches it (it is the
            # `viewer` service), a clone builds it (stack/images/README.md).
            raise RunnerError(f"the viewer image {viewer_image} is missing: pull or build it "
                              "(stack/images/README.md)")
        name = self._container(VIEWER_APP)
        with self._budget_lock:
            # No room check: a viewer must not ask to stop the game it would
            # show. Its fixed cap counts toward the budget for later launches.
            apps = self._apps()
            used = {_int(c["Labels"]["couchdogs.appid"]) for c in apps
                    if c.get("State") in RUNNING_STATES and _name(c) != name}
            appid = _free_appid(used)
            _, body = viewer_spec(device, appid, self.env, title)
            if self.docker.inspect(name) is not None:  # another device's, or exited
                self._remove(name, stop=True)
            self.docker.create(name, body)
            try:
                self.docker.start(name)
            except DockerError:
                self.docker.remove(name)
                raise
            log(f"showing {device}'s screen, appid {appid}")
            with self._lock:
                self._launched = (appid, self.clock())
                self._launch_shown = False
                self._unshown_stopped = None
        self._show(VIEWER_APP, name, appid, "short")

    def _stop_locked(self, name: str, app_id: str):
        self._remove(name, stop=True)
        if self.front() == app_id:
            self.go_home()

    def stop(self, app_id: str) -> dict:
        with self._launch_lock:
            name = self._container(app_id)
            try:
                info = self.docker.inspect(name)
                if info is not None:
                    self._stop_locked(name, app_id)
                elif self.front() == app_id:
                    self.go_home()
            except DockerError as e:
                raise RunnerError(str(e)) from None
        return self.state()

    # --- The 1 s loop ----------------------------------------------------

    def reconcile(self):
        """One pass: drop exited apps, Home if the front app is gone, tag
        windows, keep the baselayer on the app in front.

        A runner with no TV (ADR 0032) has no screen to reconcile and no
        household work that a pass does: it returns at once, so nothing tries
        to read an X display that is not there."""
        if not self.has_screen:
            return
        # A launch or stop in progress owns the containers (and may hold the
        # lock through a pull): removal waits for the next pass, Home and the
        # screen do not.
        owner = self._launch_lock.acquire(blocking=False)
        try:
            apps = [c for c in self._apps() if c["Labels"]["couchdogs.screen"] == self.screen_id]
            if owner:
                self._stop_stale(apps)
                self._clean_up(apps)
                self._drop_viewer_behind(apps)
            self._home_if_front_gone(self._running(apps), owner)
            if owner:
                # After Home has settled the front: freezing stops an app
                # somebody may still want, so it waits for this pass's front.
                self._freeze(self._running(apps))
        except DockerError as e:
            log(f"reconcile: {e}")
            return
        finally:
            if owner:
                self._launch_lock.release()
            # Every pass, even a failed one: padd forgets the front when it
            # restarts, and its /front compares the container's identity, so
            # a recreated shell or app gets its pads plugged in again. Cost
            # per pass: one HTTP call to padd, one container inspect in padd.
            self._send_front()
        self._sync_screen(self._running(apps))

    def _stop_stale(self, apps: list[dict]):
        """Stops the apps that outlived their screen. Removing one leaves its
        front gone, so _home_if_front_gone reopens it like one a GPU reset
        took (the screen came up fresh a moment ago)."""
        with self._lock:
            stale, self._stale = self._stale, set()
        for c in apps:
            name = _name(c)
            if name in stale and c.get("State") in RUNNING_STATES:
                log(f"{name} started before its screen, stopping it")
                try:
                    self._remove(name, stop=True)
                except DockerError as e:
                    log(f"reconcile: {e}")
                c["State"] = "removed"  # this pass must not see it running

    def _clean_up(self, apps: list[dict]):
        for c in apps:
            if c.get("State") in GONE_STATES:
                log(f"{_name(c)} exited, removing it")
                try:
                    self._remove(_name(c), stop=False)
                except DockerError as e:  # one stuck container must not keep the TV off Home
                    log(f"reconcile: {e}")

    def _drop_viewer_behind(self, apps: list[dict]):
        """A viewer that is not in front (an app was launched over it) shows
        nobody anything but still plays the device's sound."""
        name = self._container(VIEWER_APP)
        if self.front() == VIEWER_APP or not any(
                _name(c) == name and c.get("State") not in GONE_STATES for c in apps):
            return
        log(f"{name} is not in front, removing it")
        try:
            self._remove(name, stop=True)
        except DockerError as e:
            log(f"reconcile: {e}")

    def _home_if_front_gone(self, running: dict[str, dict], owner: bool):
        front = self.front()
        if front is None or front in running:
            return
        # Switching devices replaces the viewer under the launch lock with
        # the front staying "watch": a missing viewer then is the switch, not
        # an end. The first pass that gets the lock decides.
        if front == VIEWER_APP and not owner:
            return
        # The list may predate a launch that just made this app the front:
        # ask Docker about this one container now (a launch sets the front
        # only after start, so a fresh look sees it running).
        info = self.docker.inspect(self._container(front)) or {}
        if (info.get("State") or {}).get("Running"):
            return
        with self._lock:
            if self._front != front:  # Home or another app since
                return
        # Gone with its screen: the screen is down or fresh now, or came back
        # a moment ago (an app can take a while to notice its display went).
        # An xprop that timed out is no answer, not an unset baselayer: only a
        # screen that answers without one counts as fresh.
        fresh = self._screen_fresh_at
        restarted = (not self.screen.ready() or self.screen.baselayer_unset()
                     or (fresh is not None and self.clock() - fresh < SCREEN_RESTART_WINDOW))
        log(f"{front} in front is gone, back to the shell"
            + (" (its screen restarted)" if restarted else ""))
        self.go_home()
        if restarted and front != VIEWER_APP:  # a viewer is not a recipe to reopen
            with self._lock:
                self._reopen = front

    def _sync_screen(self, running: dict[str, dict]):
        up = self.screen.ready()
        if up != self._screen_up:
            log("screen up" if up else "screen down")
            self._screen_up = up
        if not up:
            with self._lock:
                self._focused = None
            self._watch_blank(False)
            return

        hosts = {_name(c): _int(c["Labels"]["couchdogs.appid"]) for c in running.values()}
        hosts[self.shell_container] = SHELL_APPID
        with self._lock:
            launched = self._launched
        starting = None
        if launched:
            appid, when = launched
            # Only a fresh launch: later, helper windows could grab its appid.
            if self.clock() - when < STARTING_WINDOW and appid in hosts.values():
                starting = appid
        for window_id, appid in assign(self.screen.windows(), hosts, starting).items():
            if not self.screen.tag(window_id, appid):
                log(f"could not tag window {window_id} with {appid}")

        # Under the lock: a Home press between reading and setting would
        # otherwise be undone.
        with self._lock:
            base = self.screen.baselayer()
            if base is None:  # a Gamescope that never had one set: just started
                self._screen_fresh_at = self.clock()
                # Every app here started before this Gamescope, except one
                # launched onto it just now.
                self._stale = {name for name, appid in hosts.items()
                               if name != self.shell_container and appid != starting}
            if base != self._front_appid:
                log(f"baselayer is {base}, setting {self._front_appid}")
                self._set_baselayer(self._front_appid)
            # Read after tagging, under the lock: a front switch since would
            # otherwise get the old app's focus.
            self._focused = self.screen.focused()
            # base None is a fresh Gamescope (set just now) or no answer: not blank yet.
            blank = self._front is None and base == SHELL_APPID and self._focused is None
            shown = self._front if self._front is not None and self._focused == self._front_appid else None
            if shown is not None:
                # It did come up: the unshown watchdog must never stop it now.
                self._launch_shown = True
            # A screen with no baselayer has just started: its apps may have
            # outlived the old one and _stop_stale reopens them on a later
            # pass. Do not read that as "the launch never showed".
            have_baselayer = base is not None
        if shown is not None and shown != self._shown_app:
            self.on_shown()
        self._shown_app = shown
        self._watch_blank(blank)
        if have_baselayer:
            self._watch_unshown(shown)
        self._reopen_if_due()

    def _watch_blank(self, blank: bool):
        """Heals a TV whose home is not shown by restarting its screen."""
        if self.screen_id != SCREEN or not self.tv_present or not blank:
            self._blank_since = None
            return
        now = self.clock()
        if self._blank_since is None:
            self._blank_since = now
            return
        gone = now - self._blank_since
        if gone < BLANK_AFTER:
            return
        self._blank_since = now  # the next try, if any, is BLANK_AFTER from here
        self._dump_focus()
        self._blank_screens = [t for t in self._blank_screens if now - t < BLANK_SCREEN_EVERY]
        if len(self._blank_screens) < BLANK_SCREEN_MAX:
            self._blank_screens.append(now)
            log(f"home not on screen for {int(gone)} s, restarting {TV_SCREEN}; {self.screen.describe()}")
            self._restart(TV_SCREEN)
        else:
            log(f"home not on screen for {int(gone)} s, the screen was already restarted "
                f"{BLANK_SCREEN_MAX} times in {BLANK_SCREEN_EVERY // 60} min, waiting; {self.screen.describe()}")

    def _watch_unshown(self, shown: str | None):
        """Stops a launched app stuck in front without its window, and goes Home.

        The bug this heals: the runner sets the baselayer to the app and padd
        routes its pads there, but Gamescope stays focused on the shell, so the
        TV shows a frozen frame and nothing takes input. Once UNSHOWN_AFTER
        passes without the app ever being focused, stop it the normal way and
        name it in a notice, rather than leave a dead picture (and never leave
        it running behind the home).
        """
        if shown is not None or not self._screen_up:
            return
        with self._lock:
            front = self._front
            if front is None or self._launch_shown or self._unshown_stopped == front:
                return
            launched = self._launched
            if launched is None or launched[0] != self._front_appid:
                return
            if self.clock() - launched[1] < UNSHOWN_AFTER:
                return
            self._unshown_stopped = front
            appid = self._front_appid
        # Stop on the launch lock (a stop may wait out its 15 s grace): the 1 s
        # pass must not hold on it.
        self._start(lambda: self._stop_unshown(front, appid))

    def _stop_unshown(self, app_id: str, appid: int):
        """Stop the app the unshown watchdog caught, if it is still in front."""
        with self._launch_lock:
            with self._lock:
                if self._front != app_id or self._front_appid != appid or self._launch_shown:
                    return  # it showed, or the player picked something else meanwhile
            recipes, _ = self._recipes()
            recipe = recipes.get(app_id)
            title = recipe.title if recipe is not None else app_id
            log(f"{app_id} in front for {UNSHOWN_AFTER} s without its window, stopping it")
            try:
                self._stop_locked(self._container(app_id), app_id)
            except DockerError as e:
                log(f"could not stop {app_id}: {e}")
                with self._lock:
                    self._unshown_stopped = None  # a later pass tries again
                return
            self.notify(f"{title} did not open")

    def _dump_focus(self):
        """Has Gamescope write its own focus state (focus window, input focus,
        overlay, per-connector focus) into the TV screen's log before a heal:
        the root properties alone never said why nothing was focused."""
        try:
            code, _ = self.docker.exec(TV_SCREEN, [
                "sh", "-c", 'XDG_RUNTIME_DIR="${SCREEN_RUN_DIR:-/run/couchdogs}" exec gamescopectl focus_info'],
                timeout=5)
        except Exception as e:  # a dump must never stop the heal
            code = f"error {e}"
        log(f"gamescope focus_info into the {TV_SCREEN} log: {code}")

    def restart_screen(self, why: str):
        """Restarts the TV's screen container in the background: a new picture
        size (ADR 0034) needs a new Gamescope. The apps on it are reopened as
        after any screen restart (stale apps, _reopen_if_due)."""
        log(f"restarting {TV_SCREEN}: {why}")
        self._restart(TV_SCREEN)

    def _restart(self, name: str):
        def run():
            try:
                self.docker.restart(name)
            except DockerError as e:
                log(f"could not restart {name}: {e}")
        self._start(run)

    def _reopen_if_due(self):
        """Opens the app a screen restart took away, at its own start (a
        recipe starts ES-DE's menu, never the game that was running)."""
        with self._lock:
            app_id, self._reopen = self._reopen, None
            if app_id is None:
                return
            if self._front is not None:  # the player picked something meanwhile
                return
            last = self._reopened.get(app_id)
            now = self.clock()
            if last is not None and now - last < REOPEN_EVERY:
                log(f"not opening {app_id} again: it was reopened after a screen restart "
                    f"{int(now - last)} s ago")
                return
            self._reopened[app_id] = now
        log(f"opening {app_id} again after a screen restart")

        def reopen():
            # This thread may have waited behind the player's own launch: look
            # again under the launch lock, so it never replaces their choice.
            with self._launch_lock:
                front = self.front()
                if front is not None:
                    log(f"not opening {app_id} again: {front} is in front")
                    return
                try:
                    self._launch(app_id, False, False)
                except (RunnerError, DockerError) as e:
                    log(f"could not open {app_id} again: {e}")
        self._start(reopen)
